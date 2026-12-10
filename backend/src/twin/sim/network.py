"""Network simulation: linehaul trucks between the hub and the depots, and
delivery trucks from each depot to customers. Runs on the hub's SimPy clock.

Link between the two levels
  A linehaul truck leaves the hub when the hub has loaded it (hub departure
  event), drives to its depot, unloads and drives back. If the same truck is
  scheduled for a later run from the hub, its return is that run's arrival at
  the hub. A delay on the road therefore moves a dock appointment in the hub.

Delivery trucks drive the tours planned for today's customer deliveries
(yesterday's orders), wait if they are early, and are late if they arrive
after the customer's window closes.
"""

from __future__ import annotations

from collections.abc import Callable, Generator, Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import simpy

from twin.domain import DeliveryStop, Direction, TruckAppointment
from twin.network import Network
from twin.opt.tours import TourPlan, Truck, plan_tours, service_s
from twin.rng import stream
from twin.sim.hub import HubSim

Proc = Generator[simpy.Event, Any, None]
Planner = Callable[..., TourPlan]

NETWORK_KPIS = ("delivery_on_time_pct", "fleet_km", "linehaul_delay_min", "trucks_on_road")
LATE_LINEHAUL_S = 1800.0
SAME_TRUCK_SLACK_S = 900.0


@dataclass
class Vehicle:
    id: str
    kind: str  # linehaul or delivery
    home: str
    rng: np.random.Generator
    at: str
    leg: tuple[str, str, float, float] | None = None  # from, to, start, end
    km: float = 0.0
    status: str = "idle"


@dataclass
class LinehaulRun:
    appt: TruckAppointment
    vehicle: str
    planned_arrival_depot_s: float
    departed_hub_s: float | None = None
    arrived_depot_s: float | None = None

    @property
    def delay_s(self) -> float | None:
        """Minutes behind plan at the depot, in seconds; arriving early counts as zero."""
        if self.arrived_depot_s is None:
            return None
        return max(0.0, self.arrived_depot_s - self.planned_arrival_depot_s)


@dataclass
class Visit:
    stop: DeliveryStop
    vehicle: str
    arrival_s: float
    late_s: float


@dataclass
class NetworkResult:
    final: dict[str, float | None]
    samples: list[dict[str, Any]]
    runs: list[LinehaulRun]
    visits: list[Visit]
    plans: dict[str, TourPlan]
    vehicles: dict[str, Vehicle] = field(default_factory=dict)


class NetworkSim:
    def __init__(
        self,
        network: Network,
        hub: HubSim,
        deliveries: Sequence[DeliveryStop],
        *,
        planner: Planner = plan_tours,
    ) -> None:
        self.net = network
        self.hub = hub
        self.env = hub.env
        self.seed = hub.data.seed
        self.deliveries = list(deliveries)
        self.vehicles: dict[str, Vehicle] = {}
        self.runs: list[LinehaulRun] = []
        self.visits: list[Visit] = []
        self.samples: list[dict[str, Any]] = []
        self.plans: dict[str, TourPlan] = {}
        self.trucks: dict[str, list[Truck]] = {}
        f = network.fleet
        for depot in network.depots:
            trucks = [
                Truck(
                    f"{depot}-D{i + 1}",
                    depot,
                    f.delivery_capacity,
                    f.delivery_start_s,
                    f.delivery_end_s,
                )
                for i in range(f.delivery_per_depot)
            ]
            self.trucks[depot] = trucks
            stops = [s for s in self.deliveries if s.depot == depot]
            self.plans[depot] = planner(
                stops,
                trucks,
                duration=network.duration,
                distance=network.distance,
                per_stop=f.service_s_per_stop,
                per_pallet=f.service_s_per_pallet,
            )

    # ------------------------------------------------------------------ setup
    def _vehicle(self, vid: str, kind: str, home: str) -> Vehicle:
        v = Vehicle(vid, kind, home, stream(self.seed, vid), home)
        self.vehicles[vid] = v
        return v

    def _linehaul_schedule(self) -> list[tuple[Vehicle, list[LinehaulRun]]]:
        """One truck per depot; it does a later run too if it can be back in time."""
        out = []
        outbound = [a for a in self.hub.data.appointments if a.direction is Direction.OUTBOUND]
        for depot in self.net.depots:
            runs = sorted(
                (a for a in outbound if a.site_id == depot),
                key=lambda a: a.planned_departure_s or 0,
            )
            drive = self.net.planned_duration(self.net.hub, depot)
            back = self.net.planned_duration(depot, self.net.hub)
            chains: list[list[TruckAppointment]] = []
            for a in runs:
                last = chains[-1][-1] if chains else None
                if (
                    last is not None
                    and (last.planned_departure_s or 0)
                    + drive
                    + self.net.fleet.linehaul_unload_s
                    + back
                    + SAME_TRUCK_SLACK_S
                    <= a.planned_arrival_s
                ):
                    chains[-1].append(a)
                else:
                    chains.append([a])
            for k, chain in enumerate(chains):
                v = self._vehicle(f"LH-{depot}-{k + 1}", "linehaul", self.net.hub)
                out.append(
                    (
                        v,
                        [LinehaulRun(a, v.id, (a.planned_departure_s or 0) + drive) for a in chain],
                    )
                )
        return out

    def start(self) -> None:
        for v, runs in self._linehaul_schedule():
            for run in runs[1:]:
                self.hub.arrival_events[run.appt.id] = self.env.event()
            self.runs.extend(runs)
            self.env.process(self._linehaul(v, runs))
        procs = [self.env.process(self._sampler())]
        tours = []
        for depot, plan in self.plans.items():
            for tid, seq in plan.tours.items():
                if seq:
                    v = self._vehicle(tid, "delivery", depot)
                    tours.append(self.env.process(self._delivery(v, seq)))
        self.tours_done = self.env.all_of(tours)
        self._sampler_proc = procs[0]

    # -------------------------------------------------------------- processes
    def _drive(self, v: Vehicle, to: str) -> Proc:
        dt = self.net.duration(v.at, to) * float(v.rng.lognormal(0.0, 0.08))
        v.leg = (v.at, to, self.env.now, self.env.now + dt)
        yield self.env.timeout(dt)
        v.km += self.net.distance(v.at, to) / 1000
        v.at, v.leg = to, None

    def _linehaul(self, v: Vehicle, runs: list[LinehaulRun]) -> Proc:
        hub, depot = self.net.hub, runs[0].appt.site_id
        for k, run in enumerate(runs):
            v.status = "loading at hub"
            run.departed_hub_s = yield self.hub.departed[run.appt.id]
            v.status = f"to {depot}"
            yield from self._drive(v, depot)
            run.arrived_depot_s = self.env.now
            v.status = f"unloading in {depot}"
            yield self.env.timeout(self.net.fleet.linehaul_unload_s)
            v.status = "back to hub"
            yield from self._drive(v, hub)
            if k + 1 < len(runs):
                self.hub.arrival_events[runs[k + 1].appt.id].succeed(self.env.now)
        v.status = "done"

    def _delivery(self, v: Vehicle, seq: Sequence[str]) -> Proc:
        f = self.net.fleet
        by_id = {s.id: s for s in self.deliveries}
        yield self.env.timeout(max(0.0, f.delivery_start_s - self.env.now))
        for sid in seq:
            s = by_id[sid]
            v.status = f"to {self.net.nodes[s.node_id].name}"
            yield from self._drive(v, s.node_id)
            self.visits.append(
                Visit(s, v.id, self.env.now, max(0.0, self.env.now - s.window_end_s))
            )
            v.status = f"at {self.net.nodes[s.node_id].name}"
            yield self.env.timeout(max(0.0, s.window_start_s - self.env.now))
            yield self.env.timeout(service_s(s, f.service_s_per_stop, f.service_s_per_pallet))
        v.status = "back to depot"
        yield from self._drive(v, v.home)
        v.status = "done"

    def _sampler(self) -> Proc:
        while True:
            self.samples.append(self.sample())
            if self.env.now >= self.hub.horizon:
                return
            yield self.env.timeout(self.hub.t.kpi_interval_s)

    # ------------------------------------------------------------------- KPIs
    def sample(self) -> dict[str, Any]:
        delays = [r.delay_s for r in self.runs if r.delay_s is not None]
        visited = self.visits
        return {
            "t_s": self.env.now,
            "delivery_on_time_pct": (
                100.0 * sum(1 for x in visited if x.late_s == 0) / len(visited) if visited else None
            ),
            "fleet_km": sum(v.km for v in self.vehicles.values()),
            "linehaul_delay_min": (sum(delays) / len(delays) / 60) if delays else None,
            "trucks_on_road": float(sum(1 for v in self.vehicles.values() if v.leg is not None)),
        }

    def result(self) -> NetworkResult:
        delays = [r.delay_s for r in self.runs if r.delay_s is not None]
        late = [x for x in self.visits if x.late_s > 0]
        final: dict[str, float | None] = {
            "delivery_stops": float(len(self.visits)),
            "delivery_on_time_pct": (
                100.0 * (len(self.visits) - len(late)) / len(self.visits) if self.visits else None
            ),
            "delivery_late_min": sum(x.late_s for x in late) / 60,
            "delivery_km": sum(v.km for v in self.vehicles.values() if v.kind == "delivery"),
            "delivery_trucks": float(
                sum(1 for v in self.vehicles.values() if v.kind == "delivery")
            ),
            "linehaul_km": sum(v.km for v in self.vehicles.values() if v.kind == "linehaul"),
            "linehaul_trucks": float(
                sum(1 for v in self.vehicles.values() if v.kind == "linehaul")
            ),
            "linehaul_delay_min": (sum(delays) / len(delays) / 60) if delays else None,
            "linehauls_late": float(sum(1 for d in delays if d > LATE_LINEHAUL_S)),
        }
        return NetworkResult(
            final, [*self.samples, self.sample()], self.runs, self.visits, self.plans, self.vehicles
        )
