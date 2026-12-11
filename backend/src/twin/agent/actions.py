"""Pending, approved, applied and rejected dispatcher actions.

The agent can only *propose*. `approve` is called by the UI endpoint alone;
`apply` refuses anything that is not approved. Both rules are tested.
"""

from __future__ import annotations

import hashlib
import threading
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from twin.sim.changes import Change

if TYPE_CHECKING:
    from twin.live import LiveTower


@dataclass
class Action:
    id: str
    scenario_id: str
    changes: list[Change]
    rationale: str
    before: dict[str, float | None]
    after: dict[str, float | None]
    status: str = "pending"  # pending | approved | applied | rejected
    created: float = field(default_factory=time.time)
    decided: float | None = None
    outcomes: list[tuple[str, str]] = field(default_factory=list)

    def public(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "scenario_id": self.scenario_id,
            "changes": [c.describe() for c in self.changes],
            "rationale": self.rationale,
            "before": self.before,
            "after": self.after,
            "status": self.status,
            "outcomes": self.outcomes,
        }


class ActionStore:
    def __init__(self) -> None:
        self._items: dict[str, Action] = {}
        self._lock = threading.Lock()

    def propose(self, **kw: Any) -> Action:
        with self._lock:
            raw = f"{kw['scenario_id']}-{len(self._items)}-{time.time()}".encode()
            a = Action(id="A-" + hashlib.sha1(raw).hexdigest()[:8], **kw)
            self._items[a.id] = a
            return a

    def get(self, action_id: str) -> Action | None:
        return self._items.get(action_id)

    def all(self) -> list[Action]:
        return sorted(self._items.values(), key=lambda a: a.created, reverse=True)

    def approve(self, action_id: str) -> Action:
        """Called only by the UI endpoint after a person clicks approve."""
        a = self._items[action_id]
        if a.status != "pending":
            raise ValueError(f"action {action_id} is {a.status}")
        a.status, a.decided = "approved", time.time()
        return a

    def reject(self, action_id: str) -> Action:
        a = self._items[action_id]
        if a.status != "pending":
            raise ValueError(f"action {action_id} is {a.status}")
        a.status, a.decided = "rejected", time.time()
        return a

    def apply(self, action_id: str, live: LiveTower) -> Action:
        a = self._items[action_id]
        if a.status != "approved":
            raise PermissionError(f"action {action_id} is {a.status}; approve it first")
        a.outcomes = live.add_changes(*a.changes)
        a.status = "applied"
        return a
