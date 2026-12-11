"""Changes to a simulated day: disruptions that happen and actions a dispatcher takes.

A scenario is the day's seed plus a list of changes with the time they take
effect. The live simulation and every forked scenario are built the same way,
so a fork at time t is the live day replayed to t with one more change.
"""

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class ChangeKind(StrEnum):
    # disruptions
    DELAY_TRUCK = "delay_truck"  # target: appointment id, value: minutes
    ROAD_DELAY = "road_delay"  # target: "A>B" node pair, value: time factor (1.5 = +50 %)
    FORKLIFT_BREAKDOWN = "forklift_breakdown"  # value: minutes
    # actions
    SPARE_TRUCK = "spare_truck"  # target: outbound appointment id, value: minutes until arrival
    DOCK_POLICY = "dock_policy"  # option: fifo | cpsat
    PICK_POLICY = "pick_policy"  # option: single | batch | batch_route
    EXTRA_FORKLIFT = "extra_forklift"  # value: how many
    REPLAN_TOURS = "replan_tours"  # re-plan depot tours with known road delays


DISRUPTIONS = {ChangeKind.DELAY_TRUCK, ChangeKind.ROAD_DELAY, ChangeKind.FORKLIFT_BREAKDOWN}
ACTIONS = set(ChangeKind) - DISRUPTIONS


class Change(BaseModel):
    model_config = ConfigDict(frozen=True)

    kind: ChangeKind
    at_s: float = Field(ge=0, description="Seconds from 06:00 when the change takes effect")
    target: str = ""
    value: float = 0.0
    option: str = ""

    @property
    def is_action(self) -> bool:
        return self.kind in ACTIONS

    def describe(self) -> str:
        k = self.kind
        if k is ChangeKind.DELAY_TRUCK:
            return f"truck {self.target} late by {self.value:g} min"
        if k is ChangeKind.ROAD_DELAY:
            return f"road {self.target} slower by {round((self.value - 1) * 100)} %"
        if k is ChangeKind.FORKLIFT_BREAKDOWN:
            return f"forklift breakdown for {self.value:g} min"
        if k is ChangeKind.SPARE_TRUCK:
            return f"spare truck for {self.target}, arriving in {self.value:g} min"
        if k is ChangeKind.DOCK_POLICY:
            return f"dock doors assigned by {self.option}"
        if k is ChangeKind.PICK_POLICY:
            return f"picking policy {self.option}"
        if k is ChangeKind.EXTRA_FORKLIFT:
            return f"{self.value:g} extra forklift(s)"
        return "delivery tours re-planned with current road times"
