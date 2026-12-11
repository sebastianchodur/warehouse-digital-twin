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
    replaced: bool = False  # a spare truck took this run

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
        self.planner = planner
        # Corridor delays of this run only; the shared Network object is never changed.
        self.corridor: dict[frozenset[str], float] = dict(network.corridor_factor)
        self.vehicles: dict[str, Vehicle] = {}
        self.runs: list[LinehaulRun] = []
        self.visits: list[Visit] = []
        self.samples: list[dict[str, Any]] = []
        self.plans: dict[str, TourPlan] = {}
        self.trucks: dict[str, list[Truck]] = {}
        self.replaced: dict[str, simpy.Event] = {}
        self.extra_delay_s: dict[str, float] = {}
        self.spares = 0
        self.tours_started = False
        f = network.fleet
        for depot in network.depots:
            self.trucks[depot] = [
                Truck(
                    f"{depot}-D{i + 1}",
                    depot,
                    f.delivery_capacity,
                    f.delivery_start_s,
                    f.delivery_end_s,
                )
                for i in range(f.delivery_per_depot)
            ]
            self.plans[depot] = self._plan(depot)

    def duration(self, a: str, b: str) -> float:
        """Driving time today, with this run's corridor delays."""
        return self.net.planned_duration(a, b) * self.corridor.get(frozenset((a, b)), 1.0)

    def _plan(self, depot: str) -> TourPlan:
        f = self.net.fleet
        return self.planner(
            [s for s in self.deliveries if s.depot == depot],
            self.trucks[depot],
            duration=self.duration,
            distance=self.net.distance,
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
            for k, run in enumerate(runs):
                self.replaced[run.appt.id] = self.env.event()
                if k:
                    self.hub.arrival_events[run.appt.id] = self.env.event()
                    v.status = "planned"
            self.runs.extend(runs)
            self.env.process(self._linehaul(v, runs))
        self._sampler_proc = self.env.process(self._sampler())
        self.tours_done = self.env.all_of(
            [self.env.process(self._depot(d)) for d in self.net.depots]
        )

    # ------------------------------------------------------ changes during the day
    def run_of(self, appt_id: str) -> LinehaulRun:
        return next(r for r in self.runs if r.appt.id == appt_id and not r.replaced)

    def set_corridor(self, a: str, b: str, factor: float) -> None:
        self.corridor[frozenset((a, b))] = factor

    def delay_chained(self, appt_id: str, delay_s: float) -> None:
        """Delay a run whose arrival depends on the truck coming back from the depot."""
        self.extra_delay_s[appt_id] = self.extra_delay_s.get(appt_id, 0.0) + delay_s

    def book_spare(self, appt_id: str, lead_s: float) -> str:
        """A spare truck from a carrier takes this run; it arrives at the hub after lead_s."""
        run = self.run_of(appt_id)
        if run.departed_hub_s is not None:
            raise ValueError(f"{appt_id} has already left the hub")
        self.spares += 1
        spare = self._vehicle(f"LH-SPARE-{self.spares}", "linehaul", self.net.hub)
        spare.status = f"booked for {appt_id}"
        run.replaced = True
        self.hub.set_arrival(appt_id, self.env.now + lead_s)
        new = LinehaulRun(run.appt, spare.id, run.planned_arrival_depot_s)
        self.runs.append(new)
        self.replaced[appt_id].succeed()
        self.env.process(self._spare(spare, new))
        return spare.id

    def replan_tours(self) -> None:
        if self.tours_started:
            raise ValueError("delivery tours have already started")
        for depot in self.net.depots:
            self.plans[depot] = self._plan(depot)

    # -------------------------------------------------------------- processes
    def _drive(self, v: Vehicle, to: str) -> Proc:
        dt = self.duration(v.at, to) * float(v.rng.lognormal(0.0, 0.08))
        v.leg = (v.at, to, self.env.now, self.env.now + dt)
        yield self.env.timeout(dt)
        v.km += self.net.distance(v.at, to) / 1000
        v.at, v.leg = to, None

    def _to_depot_and_back(self, v: Vehicle, run: LinehaulRun) -> Proc:
        depot = run.appt.site_id
        v.status = f"to {depot}"
        yield from self._drive(v, depot)
        run.arrived_depot_s = self.env.now
        v.status = f"unloading in {depot}"
        yield self.env.timeout(self.net.fleet.linehaul_unload_s)
        v.status = "back to hub"
        yield from self._drive(v, self.net.hub)

    def _linehaul(self, v: Vehicle, runs: list[LinehaulRun]) -> Proc:
        for k, run in enumerate(runs):
            aid = run.appt.id
            v.status = "to hub" if k == 0 else "waiting at hub"
            departed = self.hub.departed[aid]
            yield self.env.any_of([departed, self.replaced[aid]])
            if departed.triggered:
                run.departed_hub_s = departed.value
                yield from self._to_depot_and_back(v, run)
            elif k == 0:
                # The run went to a spare truck; this truck still reaches the hub late.
                original = run.appt.arrival_s + self.extra_delay_s.get(aid, 0.0)
                yield self.env.timeout(max(0.0, original - self.env.now))
            if k + 1 < len(runs):
                nxt = runs[k + 1].appt
                v.status = "waiting at hub"
                ready = max(self.env.now, nxt.planned_arrival_s) + self.extra_delay_s.get(
                    nxt.id, 0.0
                )
                yield self.env.timeout(ready - self.env.now)
                event = self.hub.arrival_events[nxt.id]
                if not event.triggered:
                    event.succeed(self.env.now)
        v.status = "done"

    def _spare(self, v: Vehicle, run: LinehaulRun) -> Proc:
        run.departed_hub_s = yield self.hub.departed[run.appt.id]
        yield from self._to_depot_and_back(v, run)
        v.status = "done"

    def _depot(self, depot: str) -> Proc:
        yield self.env.timeout(max(0.0, self.net.fleet.delivery_start_s - self.env.now))
        self.tours_started = True
        tours = []
        for tid, seq in self.plans[depot].tours.items():
            if seq:
                v = self._vehicle(tid, "delivery", depot)
                tours.append(self.env.process(self._delivery(v, seq)))
        yield self.env.all_of(tours)

    def _delivery(self, v: Vehicle, seq: Sequence[str]) -> Proc:
        f = self.net.fleet
        by_id = {s.id: s for s in self.deliveries}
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
    def _delays(self) -> list[float]:
        return [r.delay_s for r in self.runs if r.delay_s is not None and not r.replaced]

    def sample(self) -> dict[str, Any]:
        delays = self._delays()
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
        delays = self._delays()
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
            "spare_trucks": float(self.spares),
        }
        return NetworkResult(
            final, [*self.samples, self.sample()], self.runs, self.visits, self.plans, self.vehicles
        )
