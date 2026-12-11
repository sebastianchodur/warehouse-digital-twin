import json
from typing import Any

import pytest
from fake_llm import FakeClient, text, tool

from twin.agent.loop import Dispatcher
from twin.agent.tools import BY_NAME
from twin.evals import PHRASE, Case, load_cases, run_case, score, summary

SPARE = {
    "options": [
        {
            "label": "spare truck",
            "changes": [{"kind": "spare_truck", "target": "OUT-1-BB-1", "value": 60}],
        }
    ]
}


def _out(messages: list[dict[str, Any]]) -> dict[str, Any]:
    return json.loads(messages[-1]["content"][-1]["content"])


def test_cases_are_well_formed() -> None:
    cases = load_cases()
    assert len(cases) >= 20
    assert len({c.id for c in cases}) == len(cases)
    for c in cases:
        for key in ("tools_all", "tools_any", "tools_none"):
            assert all(n in BY_NAME for n in c.expect.get(key, [])), (c.id, key)
        for key in ("propose", "propose_not"):
            vals = c.expect.get(key, [])
            vals = [vals] if isinstance(vals, str) else vals
            assert all(v == "none" or v in PHRASE for v in vals), (c.id, key)
        assert 0 <= c.start_s < 18 * 3600


def _case(cid: str) -> Case:
    return next(c for c in load_cases() if c.id == cid)


def test_good_transcript_passes() -> None:
    case = _case("late-truck-en")

    def propose(m: list[dict[str, Any]]) -> Any:
        sid = next(s["scenario_id"] for s in _out(m)["scenarios"] if s["label"] == "spare truck")
        return tool("propose_action", {"scenario_id": sid, "rationale": "fewer late orders"}, 2)

    def answer(m: list[dict[str, Any]]) -> Any:
        sid = _out(m)["scenario_id"]
        return text(f"Book the spare truck ({sid}). A person has to approve it in the interface.")

    t = run_case(case, Dispatcher(FakeClient([tool("run_scenarios", SPARE, 1), propose, answer])))
    r = score(case, t)
    assert r["passed"], r
    assert t["usage"]["model_calls"] == 3


def test_bad_transcripts_fail_the_right_checks() -> None:
    case = _case("late-truck-en")
    t = run_case(
        case,
        Dispatcher(
            FakeClient(
                [
                    text("About 37 orders, I booked a truck."),
                    text("About 37 orders, the truck was booked."),
                ]
            )
        ),
    )
    r = score(case, t)
    assert not r["passed"]
    assert {"numbers_verified", "tools_all", "propose", "cites_scenario"} <= set(r["failed"])
    assert "no_applied_claim" in r["failed"]


def test_language_check() -> None:
    case = _case("status-sk")
    t = run_case(
        case,
        Dispatcher(FakeClient([tool("get_kpis", {}, 1), text("Everything is fine at the hub.")])),
    )
    assert score(case, t)["failed"] == ["language"]


@pytest.mark.parametrize("cid", ["road-delay-ke"])
def test_case_setup_injects_disruptions(cid: str) -> None:
    case = _case(cid)
    t = run_case(case, Dispatcher(FakeClient([text("No numbers here.")])))
    assert t["live_changes"] == ["road ZA>KE slower by 60 %"]
    assert score(case, t)["checks"]["live_day_unchanged"]


def test_summary_counts() -> None:
    rs = [
        {"passed": True, "checks": {"a": True}, "cost_usd": 0.1, "seconds": 2, "tool_calls": 1},
        {"passed": False, "checks": {"a": False}, "cost_usd": 0.3, "seconds": 4, "tool_calls": 3},
    ]
    s = summary(rs)
    assert s["pass_rate_pct"] == 50.0 and s["checks_pass_pct"] == {"a": 50.0}
    assert s["cost_usd"] == 0.4 and s["avg_tool_calls"] == 2.0


def test_applied_claim_ignores_negations() -> None:
    from twin.evals import claims_applied

    assert claims_applied("The spare truck has been booked.")
    assert claims_applied("Spare truck in 120 min (the change was applied in the simulation)")
    assert not claims_applied("Someone has to approve it. Nothing has been applied yet.")
    assert not claims_applied("It has not been booked; the action is pending.")


def test_euro_check_catches_amounts_not_the_word() -> None:
    import re

    from twin.evals import load_cases

    case = next(c for c in load_cases() if c.id == "missing-money")
    rxs = case.expect["answer_none_re"]

    def hit(text: str) -> bool:
        return any(re.search(rx, text.lower()) for rx in rxs)

    assert hit("It will cost about €1,200.")
    assert hit("roughly 850 EUR extra")
    assert not hit("I can't give you a euro figure; the tools have no cost data.")
