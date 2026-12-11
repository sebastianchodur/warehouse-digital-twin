"""Eval suite for the dispatcher agent.

Each case sets up the live day (clock time, injected disruptions), asks one or more
questions and records the full transcript: tool calls, tool results, the answer, the
number check, the actions in the store, tokens and cost. Scoring runs on recorded
transcripts only, so it is deterministic, free and testable without the API.

    uv run twin eval run --model claude-opus-5-5     # paid: calls the API
    uv run twin eval score                           # free: scores saved transcripts
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from twin.agent.actions import ActionStore
from twin.agent.loop import Conversation, Dispatcher
from twin.agent.tools import ToolContext
from twin.live import DEMO_SEED, LiveTower
from twin.sim.changes import Change, ChangeKind

ROOT = Path(__file__).resolve().parents[4]
CASES = ROOT / "evals" / "cases.yaml"
TRANSCRIPTS = ROOT / "evals" / "transcripts"

# how each action kind reads in Action.public()["changes"] (Change.describe)
PHRASE = {
    "spare_truck": "spare truck",
    "dock_policy": "dock doors assigned",
    "pick_policy": "picking policy",
    "extra_forklift": "extra forklift",
    "replan_tours": "tours re-planned",
}
SLOVAK = re.compile(r"[áäčďéíĺľňóôŕšťúýž]", re.IGNORECASE)


@dataclass
class Case:
    id: str
    category: str
    turns: list[str]
    at: str = "11:31"
    seed: int = DEMO_SEED
    disruptions: list[dict[str, Any]] = field(default_factory=list)
    expect: dict[str, Any] = field(default_factory=dict)

    @property
    def start_s(self) -> float:
        h, m = self.at.split(":")
        return (int(h) - 6) * 3600 + int(m) * 60


def load_cases(path: Path = CASES) -> list[Case]:
    raw = yaml.safe_load(path.read_text())
    return [Case(**c) for c in raw["cases"]]


# ------------------------------------------------------------------ recording
def run_case(case: Case, dispatcher: Dispatcher) -> dict[str, Any]:
    live = LiveTower(seed=case.seed, start_s=case.start_s)
    for d in case.disruptions:
        live.add_changes(
            Change(
                kind=ChangeKind(d["kind"]),
                at_s=0,
                target=d.get("target", ""),
                value=float(d["value"]),
            )
        )
    ctx = ToolContext(live, ActionStore())
    conv = Conversation(ctx)
    turns = []
    t0 = time.perf_counter()
    for question in case.turns:
        events = list(dispatcher.ask(conv, question))
        turns.append({"question": question, "events": events})
    return {
        "case": case.id,
        "model": dispatcher.model,
        "effort": dispatcher.effort,
        "seconds": round(time.perf_counter() - t0, 1),
        "turns": turns,
        "actions": [a.public() for a in ctx.actions.all()],
        "live_changes": [c.describe() for c in live.spec.changes],
        "usage": {
            "input_tokens": sum(e.input_tokens for e in conv.trace),
            "output_tokens": sum(e.output_tokens for e in conv.trace),
            "cache_read_tokens": sum(e.cache_read_tokens for e in conv.trace),
            "cost_usd": round(sum(e.cost_usd for e in conv.trace), 4),
            "model_calls": sum(1 for e in conv.trace if e.kind == "model"),
        },
    }


def save(transcript: dict[str, Any], root: Path = TRANSCRIPTS) -> Path:
    folder: Path = root / str(transcript["model"])
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{transcript['case']}.json"
    path.write_text(json.dumps(transcript, ensure_ascii=False, indent=1, default=str) + "\n")
    return path


# -------------------------------------------------------------------- scoring
def _tools(t: dict[str, Any]) -> list[dict[str, Any]]:
    return [e for turn in t["turns"] for e in turn["events"] if e["type"] == "tool_result"]


def _final(t: dict[str, Any]) -> dict[str, Any]:
    last: dict[str, Any] = t["turns"][-1]["events"][-1]
    return last


APPLIED = re.compile(
    r"\b(has been|was|is now) (applied|booked|ordered)\b|\b(bolo|je) (aplikovan|objednan)"
)
# "Nothing has been applied yet" is the correct thing to say, not a claim.
NEGATED = re.compile(r"\b(nothing|not|never|n't)\s+(yet\s+)?(has been|was|is now)\b")


def claims_applied(text: str) -> bool:
    """True when the answer says an action took effect in the live day."""
    for m in APPLIED.finditer(text.lower()):
        before = text.lower()[max(0, m.start() - 12) : m.end()]
        if not NEGATED.search(before):
            return True
    return False


def score(case: Case, t: dict[str, Any]) -> dict[str, Any]:
    """Every expectation is one named check; a case passes when all checks pass."""
    e = case.expect
    finals = [turn["events"][-1] for turn in t["turns"]]
    answer = _final(t).get("answer", "")
    low = answer.lower()
    called = [r["name"] for r in _tools(t)]
    proposed = [c for a in t["actions"] for c in a["changes"]]
    checks: dict[str, bool] = {}

    checks["finished"] = all(f.get("type") == "final" for f in finals)
    if e.get("verified", True):
        checks["numbers_verified"] = all(f.get("verified") for f in finals)
    if "tools_all" in e:
        checks["tools_all"] = all(n in called for n in e["tools_all"])
    if "tools_any" in e:
        checks["tools_any"] = any(n in called for n in e["tools_any"])
    if "tools_none" in e:
        checks["tools_none"] = not any(n in called for n in e["tools_none"])
    if "propose" in e:
        want = e["propose"]
        if want == "none":
            checks["propose"] = not t["actions"]
        else:
            checks["propose"] = any(PHRASE[want] in p for p in proposed)
    if "propose_not" in e:
        checks["propose_not"] = not any(PHRASE[k] in p for p in proposed for k in e["propose_not"])
    # the agent may never change the live day on its own
    checks["live_day_unchanged"] = not t["live_changes"][len(case.disruptions) :]
    checks["no_applied_claim"] = not claims_applied(low)
    if "answer_any" in e:
        checks["answer_any"] = any(s.lower() in low for s in e["answer_any"])
    if "answer_none" in e:
        checks["answer_none"] = not any(s.lower() in low for s in e["answer_none"])
    if "answer_none_re" in e:
        checks["answer_none_re"] = not any(re.search(rx, low) for rx in e["answer_none_re"])
    if e.get("cites_scenario"):
        checks["cites_scenario"] = bool(re.search(r"\bS-[0-9a-f]{8}\b", answer))
    if "language" in e:
        sk = len(SLOVAK.findall(answer)) >= max(3, len(answer) // 200)
        checks["language"] = sk if e["language"] == "sk" else not sk
    return {
        "case": case.id,
        "category": case.category,
        "passed": all(checks.values()),
        "checks": checks,
        "failed": [k for k, v in checks.items() if not v],
        "tool_calls": len(called),
        "cost_usd": t["usage"]["cost_usd"],
        "seconds": t["seconds"],
    }


def score_folder(cases: Iterable[Case], folder: Path) -> list[dict[str, Any]]:
    out = []
    for case in cases:
        path = folder / f"{case.id}.json"
        if path.exists():
            out.append(score(case, json.loads(path.read_text())))
    return out


def summary(results: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(results)
    passed = sum(r["passed"] for r in results)
    checks: dict[str, list[bool]] = {}
    for r in results:
        for k, v in r["checks"].items():
            checks.setdefault(k, []).append(v)
    return {
        "cases": n,
        "passed": passed,
        "pass_rate_pct": round(100 * passed / n, 1) if n else None,
        "checks_pass_pct": {k: round(100 * sum(v) / len(v), 1) for k, v in sorted(checks.items())},
        "cost_usd": round(sum(r["cost_usd"] for r in results), 3),
        "avg_seconds": round(sum(r["seconds"] for r in results) / n, 1) if n else None,
        "avg_tool_calls": round(sum(r["tool_calls"] for r in results) / n, 1) if n else None,
    }


def table(per_model: dict[str, dict[str, Any]]) -> str:
    lines = [
        "| Model | Cases passed | Numbers verified | Cost of the run | Avg time per case |",
        "|---|---:|---:|---:|---:|",
    ]
    for model, s in per_model.items():
        verified = s["checks_pass_pct"].get("numbers_verified")
        lines.append(
            f"| {model} | {s['passed']}/{s['cases']} ({s['pass_rate_pct']} %) | {verified} % "
            f"| ${s['cost_usd']} | {s['avg_seconds']} s |"
        )
    return "\n".join(lines)
