"""A scripted stand-in for the Anthropic client, so the tool loop is tested without the API."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any


@dataclass
class Block:
    type: str
    text: str = ""
    id: str = ""
    name: str = ""
    input: dict[str, Any] = field(default_factory=dict)

    def model_dump(self) -> dict[str, Any]:
        return self.__dict__.copy()


@dataclass
class Usage:
    input_tokens: int = 100
    output_tokens: int = 20
    cache_read_input_tokens: int = 0
    cache_creation_input_tokens: int = 0


@dataclass
class Message:
    content: list[Block]
    stop_reason: str
    usage: Usage = field(default_factory=Usage)


def text(t: str) -> Message:
    return Message([Block("text", text=t)], "end_turn")


def tool(name: str, inp: dict[str, Any], i: int = 1) -> Message:
    return Message([Block("tool_use", id=f"tu_{i}", name=name, input=inp)], "tool_use")


Step = Message | Callable[[list[dict[str, Any]]], Message]


class _Stream:
    def __init__(self, msg: Message) -> None:
        self.msg = msg

    def __enter__(self) -> _Stream:
        return self

    def __exit__(self, *a: object) -> None:
        return None

    @property
    def text_stream(self) -> Iterator[str]:
        for b in self.msg.content:
            if b.type == "text":
                yield b.text

    def get_final_message(self) -> Message:
        return self.msg


class FakeClient:
    """Each call to messages.stream returns the next scripted step. A step may be a function
    of the messages so far (to copy ids from earlier tool results)."""

    def __init__(self, steps: list[Step]) -> None:
        self.steps = list(steps)
        self.calls: list[dict[str, Any]] = []
        self.messages = self

    def stream(self, **kw: Any) -> _Stream:
        self.calls.append(kw)
        step = self.steps.pop(0)
        return _Stream(step(kw["messages"]) if callable(step) else step)
