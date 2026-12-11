"""Deterministic number checker for agent answers.

Every number in an answer must appear in a tool result of the same
conversation (allowing for rounding, sign and thousands separators), or in the
user's own question. Scenario, plan and action ids in the answer must have
been issued by a tool. Identifiers such as OUT-1-BB-1 are not numbers.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

ID_RE = re.compile(r"\b(?:S|SL|A)-[0-9a-f]{8}\b")
TOKEN_RE = re.compile(
    r"\b[A-Z]{1,10}(?:[-:][A-Za-z0-9]+)+\b"  # OUT-1-BB-1, LH-BB-1, BA:Pezinok
    r"|\b(?:P|M|D|FL|PK|X|IN|OUT)\d+\b"  # P6, M4, D1, FL2
    r"|\b[A-Za-z]+\d+[A-Za-z]*\b"  # other ids with digits
)
TIME_RE = re.compile(r"\b(\d{1,2}):(\d{2})\b")
NUM_RE = re.compile(
    r"(?<![\w.])[-\u2212+]?\d{1,3}(?:[ \u00a0\u202f,]\d{3})+(?:[.,]\d+)?(?![\w])"
    r"|(?<![\w.])[-\u2212+]?\d+(?:[.,]\d+)?(?![\w])"
)
LIST_MARK_RE = re.compile(r"^\s*\d+[.)]\s", re.MULTILINE)


@dataclass
class CheckResult:
    ok: bool
    unsupported: list[str] = field(default_factory=list)
    unknown_ids: list[str] = field(default_factory=list)
    numbers_checked: int = 0


def _walk(obj: Any, nums: set[float], times: set[str], texts: list[str]) -> None:
    if isinstance(obj, bool) or obj is None:
        return
    if isinstance(obj, int | float):
        nums.add(float(obj))
    elif isinstance(obj, str):
        texts.append(obj)
        for h, m in TIME_RE.findall(obj):
            times.add(f"{int(h)}:{m}")
        for n in NUM_RE.findall(TOKEN_RE.sub(" ", ID_RE.sub(" ", obj))):
            v = _parse(n)
            if v is not None:
                nums.add(v)
    elif isinstance(obj, dict):
        for v in obj.values():
            _walk(v, nums, times, texts)
    elif isinstance(obj, list | tuple):
        for v in obj:
            _walk(v, nums, times, texts)


def _parse(raw: str) -> float | None:
    s = raw.replace("\u2212", "-").replace("\u00a0", " ").replace("\u202f", " ").strip()
    if re.fullmatch(r"[-+]?\d{1,3}(?:[ ,]\d{3})+(?:[.,]\d+)?", s):
        parts = re.split(r"[.,](?=\d{1,2}$)", s)
        head = parts[0].replace(" ", "").replace(",", "")
        dec = parts[1] if len(parts) > 1 else ""
        s = head + ("." + dec if dec else "")
    else:
        s = s.replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return None


def _decimals(raw: str) -> int:
    m = re.search(r"[.,](\d+)$", raw.strip())
    if m and not re.fullmatch(r"[-+]?\d{1,3}(?:[ ,\u00a0\u202f]\d{3})+", raw.strip()):
        return len(m.group(1))
    return 0


def _matches(x: float, nd: int, pool: set[float]) -> bool:
    for v in pool:
        for cand in (v, -v):
            if round(cand, nd) == round(x, nd) or abs(cand - x) < 1e-9:
                return True
            # an answer may round more coarsely than the tool (41.7 -> 42)
            if nd == 0 and abs(cand - x) <= 0.5 + 1e-9:
                return True
    return False


def check_answer(
    answer: str, tool_results: list[Any], question: str, issued_ids: set[str]
) -> CheckResult:
    nums: set[float] = set()
    times: set[str] = set()
    _walk(tool_results, nums, times, [])
    q_nums: set[float] = set()
    q_times: set[str] = set()
    _walk(question, q_nums, q_times, [])
    nums |= q_nums
    times |= q_times

    unknown = sorted({i for i in ID_RE.findall(answer) if i not in issued_ids})
    text = ID_RE.sub(" ", answer)
    text = LIST_MARK_RE.sub(" ", text)
    unsupported: list[str] = []
    checked = 0
    for h, m in TIME_RE.findall(text):
        checked += 1
        if f"{int(h)}:{m}" not in times:
            unsupported.append(f"{h}:{m}")
    text = TIME_RE.sub(" ", text)
    text = TOKEN_RE.sub(" ", text)
    for raw in NUM_RE.findall(text):
        x = _parse(raw)
        if x is None:
            continue
        checked += 1
        if not _matches(abs(x), _decimals(raw), {abs(v) for v in nums}):
            unsupported.append(raw.strip())
    return CheckResult(not unsupported and not unknown, unsupported, unknown, checked)


def results_text(tool_results: list[Any]) -> str:
    return json.dumps(tool_results, ensure_ascii=False)
