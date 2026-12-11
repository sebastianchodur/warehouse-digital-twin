"""One simulated day of the whole control tower: hub and network on one clock,
with disruptions and dispatcher actions applied at their times."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import simpy

from twin.domain import Dataset, DeliveryStop, Direction
from twin.layout import Layout
from twin.network import Network
from twin.opt.routing import batch_orders, s_shape, single_orders, tsp
from twin.opt.tours import plan_tours
from twin.sim.changes import Change, ChangeKind
from twin.sim.hub import HubResult, HubSim
from twin.sim.network import NetworkResult, NetworkSim, Planner

PICK_POLICIES = {
    "single": (single_orders, s_shape),
    "batch": (batch_orders, s_shape),
    "batch_route": (batch_orders, tsp),
}


@dataclass
class DayResult:
    hub: HubResult
    network: NetworkResult
    applied: list[tuple[Change, str]]  # change and the outcome ("ok" or why it failed)


class TowerSim:
    def __init__(
        self,
        layout: Layout,
        network: Network,
        data: Dataset,
        deliveries: list[DeliveryStop],
        *,
        changes: Sequence[Change] = (),
        planner: Planner = plan_tours,
        **hub_kwargs: Any,
    ) -> None:
        self.hub = HubSim(layout, data, **hub_kwargs)
        self.net = NetworkSim(network, self.hub, deliveries, planner=planner)
        self.env = self.hub.env
        self.changes = sorted(changes, key=lambda c: c.at_s)
        self.applied: list[tuple[Change, str]] = []
        self.started = False

    def start(self) -> None:
        self.hub.start()
        self.net.start()
        for c in self.changes:
            self.env.process(self._at(c))
        self.started = True

    def _at(self, c: Change) -> Any:
        yield self.env.timeout(max(0.0, c.at_s - self.env.now))
        self.applied.append((c, self.apply(c)))

    def apply(self, c: Change) -> str:
        """Apply a change now. Returns "ok" or the reason it could not be applied."""
        try:
            self._apply(c)
        except (ValueError, KeyError, StopIteration) as exc:
            return f"not applied: {exc}"
        return "ok"

    def _apply(self, c: Change) -> None:
        hub, net, now = self.hub, self.net, self.env.now
        k = c.kind
        if k is ChangeKind.DELAY_TRUCK:
            truck = hub.trucks[c.target]
            if truck.arrived_at is not None:
                raise ValueError(f"{c.target} has already arrived")
            expected = hub.expected_arrival(c.target)
            if expected is None:
                net.delay_chained(c.target, c.value * 60)
            else:
                hub.set_arrival(c.target, max(now, expected) + c.value * 60)
        elif k is ChangeKind.ROAD_DELAY:
            a, b = c.target.split(">")
            net.set_corridor(a, b, c.value)
        elif k is ChangeKind.FORKLIFT_BREAKDOWN:
            hub.break_forklift(c.value * 60)
        elif k is ChangeKind.SPARE_TRUCK:
            if hub.trucks[c.target].appt.direction is not Direction.OUTBOUND:
                raise ValueError("a spare truck can only take an outbound run")
            if hub.trucks[c.target].arrived_at is not None:
                raise ValueError(f"{c.target} is already at the hub")
            net.book_spare(c.target, c.value * 60)
        elif k is ChangeKind.DOCK_POLICY:
            if c.option not in ("fifo", "cpsat"):
                raise ValueError(f"unknown dock policy {c.option}")
            hub.dock_policy = c.option
            hub._dispatch_doors()
        elif k is ChangeKind.PICK_POLICY:
            hub.batcher, hub.sequencer = PICK_POLICIES[c.option]
        elif k is ChangeKind.EXTRA_FORKLIFT:
            for _ in range(max(1, int(c.value))):
                hub.add_forklift()
        elif k is ChangeKind.REPLAN_TOURS:
            net.replan_tours()

    def run_until(self, t_s: float) -> None:
        if not self.started:
            self.start()
        if t_s > self.env.now:
            self.env.run(until=t_s)

    def run(self) -> DayResult:
        if not self.started:
            self.start()
        done = self.env.all_of([self.hub.done, self.net.tours_done])
        stop: simpy.Event = self.env.any_of([done, self.hub.sampler])
        if not stop.triggered:
            self.env.run(until=stop)
        # Let linehaul trucks finish their last trip home, within the horizon.
        self.env.run(until=max(self.env.now + 1e-6, min(self.hub.horizon, self._last_return())))
        return DayResult(self.hub.finish(), self.net.result(), self.applied)

    def _last_return(self) -> float:
        ends = [v.leg[3] for v in self.net.vehicles.values() if v.leg is not None]
        return max(ends, default=self.env.now) + self.net.net.fleet.linehaul_unload_s + 1


def run_day(
    layout: Layout, network: Network, data: Dataset, deliveries: list[DeliveryStop], **kwargs: Any
) -> DayResult:
    return TowerSim(layout, network, data, deliveries, **kwargs).run()
