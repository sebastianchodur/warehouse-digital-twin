"""The dispatcher agent: a manual tool loop over the Anthropic Messages API.

A manual loop (not the SDK tool runner) because every model call and tool call
is traced, and because the answer must pass the number checker before it
counts. On failure the agent gets one repair round; if that also fails, the
answer is marked unverified.
"""

from __future__ import annotations

import contextlib
import json
import os
import time
import uuid
from collections.abc import Callable, Generator
from dataclasses import asdict, dataclass, field
from typing import Any

from twin.agent.checker import check_answer
from twin.agent.tools import TOOLS, ToolContext, call_tool

DEFAULT_MODEL = "claude-opus-5-5"
DEFAULT_EFFORT = "medium"
# USD per million tokens (input, output). Cache reads 0.1x input, 5-minute cache writes 1.25x.
PRICES = {
    "claude-opus-5-5": (4.0, 20.0),
    "claude-sonnet-5-5": (2.0, 10.0),
    "claude-haiku-5-5": (0.10, 0.50),
}

SYSTEM = """You are the dispatcher assistant of a logistics control tower: a hub warehouse in \
Zilina and depots in Bratislava, Kosice, Banska Bystrica, Brno and Ostrava. All data come from a \
simulation of one day; the companies are fictional.

Rules:
1. Never compute, estimate or convert a number yourself. Every number you write (counts, \
percentages, minutes, kilometres, clock times) must be copied from a tool result in this \
conversation or from the user's question. For differences use the differences the tools return. \
Do not convert units, for example minutes to hours.
2. Put the scenario id (S-xxxxxxxx) next to numbers that come from a scenario. For live KPIs use \
the scenario id that get_kpis or get_state_summary returns.
3. For every what-if question call run_scenarios with the options worth comparing. Doing nothing \
is added automatically. Check the outcome of each change: a change that was "not applied" did \
nothing.
4. When you recommend an option that contains a dispatcher action, call propose_action with its \
scenario id, then say that a person has to approve it in the interface. Never say an action has \
been applied unless apply_action returned status applied.
5. If the tools cannot give what the question needs (money, driver names, weather, anything not \
simulated), say what is missing and do not estimate it.
6. Answer in the language of the question (Slovak or English). Be brief: the answer first, then \
the comparison as a short list, then the proposal. Use clock times as the tools give them."""

Sink = Callable[["TraceEntry"], None]


@dataclass
class TraceEntry:
    conversation: str
    step: int
    kind: str  # model | tool | check
    name: str
    input: Any
    output: Any
    latency_ms: float
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    cost_usd: float = 0.0
    at: float = field(default_factory=time.time)


@dataclass
class Conversation:
    ctx: ToolContext
    id: str = field(default_factory=lambda: "C-" + uuid.uuid4().hex[:8])
    messages: list[dict[str, Any]] = field(default_factory=list)
    tool_results: list[Any] = field(default_factory=list)
    questions: list[str] = field(default_factory=list)
    trace: list[TraceEntry] = field(default_factory=list)
    step: int = 0


def _cost(model: str, usage: Any) -> float:
    pin, pout = PRICES.get(model, (0.0, 0.0))
    read = getattr(usage, "cache_read_input_tokens", 0) or 0
    write = getattr(usage, "cache_creation_input_tokens", 0) or 0
    return (
        float(
            usage.input_tokens * pin
            + read * pin * 0.1
            + write * pin * 1.25
            + usage.output_tokens * pout
        )
        / 1e6
    )


class Dispatcher:
    def __init__(
        self,
        client: Any,
        model: str | None = None,
        effort: str | None = None,
        *,
        max_steps: int = 10,
        sink: Sink | None = None,
    ) -> None:
        self.client = client
        self.model = model or os.environ.get("DISPATCHER_MODEL") or DEFAULT_MODEL
        self.effort = effort or os.environ.get("DISPATCHER_EFFORT") or DEFAULT_EFFORT
        self.max_steps = max_steps
        self.sink = sink
        self.tools = [t.schema() for t in TOOLS]

    def _trace(self, conv: Conversation, entry: TraceEntry) -> None:
        conv.trace.append(entry)
        if self.sink:
            with contextlib.suppress(Exception):  # tracing must never break an answer
                self.sink(entry)

    def ask(self, conv: Conversation, question: str) -> Generator[dict[str, Any], None, None]:
        """Answer one question. Yields events for the UI; the last one has type 'final'."""
        conv.questions.append(question)
        conv.messages.append({"role": "user", "content": question})
        answer = yield from self._loop(conv)
        result = self._check(conv, answer)
        if not result.ok:
            yield {
                "type": "repair",
                "unsupported": result.unsupported,
                "unknown_ids": result.unknown_ids,
            }
            note = (
                "Your answer contains numbers or ids that are not in any tool result of this "
                f"conversation: {', '.join(result.unsupported + result.unknown_ids)}. Rewrite the "
                "whole answer using only numbers from tool results (call a tool if you need one), "
                "or leave those numbers out."
            )
            conv.messages.append({"role": "user", "content": note})
            answer = yield from self._loop(conv)
            result = self._check(conv, answer)
        yield {
            "type": "final",
            "answer": answer,
            "verified": result.ok,
            "unsupported": result.unsupported,
            "unknown_ids": result.unknown_ids,
            "numbers_checked": result.numbers_checked,
            "cost_usd": round(sum(e.cost_usd for e in conv.trace), 4),
        }

    def _check(self, conv: Conversation, answer: str) -> Any:
        t0 = time.perf_counter()
        r = check_answer(answer, conv.tool_results, "\n".join(conv.questions), conv.ctx.issued_ids)
        self._trace(
            conv,
            TraceEntry(
                conv.id,
                conv.step,
                "check",
                "number_checker",
                answer,
                asdict(r),
                (time.perf_counter() - t0) * 1000,
            ),
        )
        return r

    def _loop(self, conv: Conversation) -> Generator[dict[str, Any], None, str]:
        text = ""
        for _ in range(self.max_steps):
            conv.step += 1
            t0 = time.perf_counter()
            with self.client.messages.stream(
                model=self.model,
                max_tokens=16000,
                system=SYSTEM,
                tools=self.tools,
                messages=conv.messages,
                thinking={"type": "adaptive"},
                output_config={"effort": self.effort},
                cache_control={"type": "ephemeral"},
            ) as stream:
                for delta in stream.text_stream:
                    yield {"type": "delta", "text": delta}
                msg = stream.get_final_message()
            usage = msg.usage
            self._trace(
                conv,
                TraceEntry(
                    conv.id,
                    conv.step,
                    "model",
                    self.model,
                    {"messages": len(conv.messages)},
                    [b.model_dump() if hasattr(b, "model_dump") else b for b in msg.content],
                    (time.perf_counter() - t0) * 1000,
                    usage.input_tokens,
                    usage.output_tokens,
                    getattr(usage, "cache_read_input_tokens", 0) or 0,
                    getattr(usage, "cache_creation_input_tokens", 0) or 0,
                    _cost(self.model, usage),
                ),
            )
            conv.messages.append({"role": "assistant", "content": msg.content})
            text = "".join(b.text for b in msg.content if b.type == "text").strip()
            if msg.stop_reason != "tool_use":
                if msg.stop_reason == "max_tokens":
                    text += "\n\n(The answer was cut off.)"
                return text
            results = []
            for block in msg.content:
                if block.type != "tool_use":
                    continue
                yield {
                    "type": "tool_call",
                    "id": block.id,
                    "name": block.name,
                    "input": block.input,
                }
                t1 = time.perf_counter()
                out, is_error = call_tool(conv.ctx, block.name, dict(block.input))
                self._trace(
                    conv,
                    TraceEntry(
                        conv.id,
                        conv.step,
                        "tool",
                        block.name,
                        block.input,
                        out,
                        (time.perf_counter() - t1) * 1000,
                    ),
                )
                if not is_error:
                    conv.tool_results.append(out)
                yield {
                    "type": "tool_result",
                    "id": block.id,
                    "name": block.name,
                    "output": out,
                    "is_error": is_error,
                }
                results.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": block.id,
                        "content": json.dumps(out, ensure_ascii=False),
                        "is_error": is_error,
                    }
                )
            conv.messages.append({"role": "user", "content": results})
        return text + "\n\n(Stopped after the maximum number of steps.)"
