"""Discrete-event simulation of the hub (SimPy).

Processes:
  inbound truck    -> waits for a dock door, forklifts unload every handling
                      unit and put it away into a storage bin
  wave release     -> every wave interval, released orders become pick tasks
  picking          -> a picker collects one order along a route, then packs it
  outbound truck   -> waits for a door, forklifts load its orders as they are
                      staged, the truck leaves when everything is loaded
  disruptions      -> forklift breakdowns take a forklift out of service

Time is seconds from shift start. Policies (putaway, route sequencing) are
injected, so solvers can replace the baselines without touching the engine.
Invariant violations are collected in `violations` instead of raising, so a
test can report all of them at once.
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Generator
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import simpy

from twin.domain import (
    Dataset,
    Direction,
    DisruptionKind,
    HandlingUnit,
    OutboundOrder,
    Product,
    StorageBin,
    TruckAppointment,
)
from twin.layout import Layout, Loc
from twin.opt.docks import INBOUND_WEIGHT, OUTBOUND_WEIGHT, DockJob, schedule_docks
from twin.opt.routing import Batcher, PickRequest, Sequencer, s_shape, single_orders
from twin.rng import stream
from twin.sim.kpi import KPI_NAMES, KpiSample

Proc = Generator[simpy.Event, Any, None]


@dataclass(slots=True)
class Mover:
    """A forklift or picker with its position, statistics and own random stream."""

    id: str
    kind: str
    speed: float
    loc: Loc
    rng: np.random.Generator
    busy_s: float = 0.0
    travel_m: float = 0.0
    task_start: float | None = None
    task: str = ""
    leg: tuple[Loc, Loc, float, float] | None = None
    down: bool = False


@dataclass(slots=True)
class StoredHu:
    id: str
    product_id: str
    qty: int
    bin_id: str


@dataclass(slots=True)
class OrderState:
    order: OutboundOrder
    staged: simpy.Event
    released_at: float | None = None
    staged_at: float | None = None
    loaded_at: float | None = None
    picked_lines: int = 0
    short_units: int = 0
    on_time: bool | None = None


@dataclass(slots=True)
class TruckState:
    appt: TruckAppointment
    arrived_at: float | None = None
    door: str | None = None
    door_at: float | None = None
    departed_at: float | None = None
    orders: list[OrderState] = field(default_factory=list)


@dataclass
class HubResult:
    seed: int
    day: int
    end_s: float
    samples: list[KpiSample]
    final: dict[str, float | None]
    orders: list[OrderState]
    trucks: list[TruckState]
    violations: list[str]
    counters: dict[str, float]


class HubSim:
    def __init__(
        self,
        layout: Layout,
        data: Dataset,
        *,
        sequencer: Sequencer = s_shape,
        batcher: Batcher = single_orders,
        horizon_s: float | None = None,
        env: simpy.Environment | None = None,
    ) -> None:
        self.layout = layout
        self.data = data
        self.t = layout.timing
        self.sequencer = sequencer
        self.batcher = batcher
        self.horizon = horizon_s if horizon_s is not None else layout.shift_seconds + 6 * 3600
        self.env = env or simpy.Environment()
        # The network simulation can replace a truck's fixed arrival time with an event
        # (a linehaul truck returning from a depot), and listens to departures.
        self.arrival_events: dict[str, simpy.Event] = {}
        self.departed: dict[str, simpy.Event] = {}
        self.products: dict[str, Product] = {p.id: p for p in data.products}
        self.bins: dict[str, StorageBin] = {b.id: b for b in layout.bins}
        self.bin_hu: dict[str, StoredHu | None] = {b.id: None for b in layout.bins}
        self.stock: dict[str, set[str]] = defaultdict(set)  # product -> bins holding it
        self.violations: list[str] = []
        self.counters: dict[str, float] = defaultdict(float)
        for hu in data.initial_hus:
            assert hu.bin_id is not None
            self._place(StoredHu(hu.id, hu.product_id, hu.qty, hu.bin_id))

        self.door_ids = [d.id for d in layout.doors]
        self.door_loc = {d.id: layout.door_loc(d) for d in layout.doors}
        # Door assignment: trucks wait in `door_queue`; `dock_policy` picks who gets a free door.
        self.dock_policy = "fifo"
        self.free_doors = list(self.door_ids)
        self.door_queue: list[tuple[TruckState, simpy.Event]] = []
        self.door_holder: dict[str, str | None] = dict.fromkeys(self.door_ids)
        self.door_busy_s = 0.0
        self.door_since: dict[str, float] = {}
        # Bins sorted by distance from each door, for the closest-free-bin putaway baseline.
        self.bins_by_door = {
            d: sorted(
                layout.bins,
                key=lambda b: (layout.travel(self.door_loc[d], layout.bin_loc(b)), b.id),
            )
            for d in self.door_ids
        }
        self.reserved: set[str] = set()

        seed = data.seed
        self.forklifts = simpy.Store(self.env)
        self.pickers = simpy.Store(self.env)
        self.movers: list[Mover] = []
        for i in range(layout.forklifts):
            m = Mover(
                f"FL{i + 1}",
                "forklift",
                layout.forklift_speed,
                layout.pack_station,
                stream(seed, f"FL{i + 1}"),
            )
            self.movers.append(m)
            self.forklifts.items.append(m)
        for i in range(layout.pickers):
            m = Mover(
                f"PK{i + 1}",
                "picker",
                layout.picker_speed,
                layout.pack_station,
                stream(seed, f"PK{i + 1}"),
            )
            self.movers.append(m)
            self.pickers.items.append(m)

        # Arrival times changed during the day (a late truck, a spare truck booked instead).
        self.arrival_at: dict[str, float] = {}
        self.arrival_changed: dict[str, simpy.Event] = {}
        self.orders = {o.id: OrderState(o, self.env.event()) for o in data.orders}
        self.trucks = {a.id: TruckState(a) for a in data.appointments}
        for st in self.orders.values():
            self.trucks[st.order.appointment_id].orders.append(st)
        self.inbound = {d.appointment_id: d for d in data.inbound}
        self.picked_line_ids: set[str] = set()
        self.picker_travel_m = 0.0
        self.picked_lines = 0
        self.loaded_times: list[float] = []
        self.door_waits: list[float] = []
        self.samples: list[KpiSample] = []

    # ---------------------------------------------------------------- helpers
    def _place(self, hu: StoredHu) -> None:
        if self.bin_hu.get(hu.bin_id) is not None:
            self.violations.append(f"bin {hu.bin_id} already holds a handling unit")
        p = self.products[hu.product_id]
        if p.hu_weight_kg > self.bins[hu.bin_id].max_weight_kg + 1e-9:
            self.violations.append(f"{hu.id} too heavy for {hu.bin_id}")
        self.bin_hu[hu.bin_id] = hu
        self.stock[hu.product_id].add(hu.bin_id)

    def _clear(self, bin_id: str) -> None:
        hu = self.bin_hu[bin_id]
        if hu is not None:
            self.stock[hu.product_id].discard(bin_id)
        self.bin_hu[bin_id] = None

    def _noise(self, m: Mover) -> float:
        return float(m.rng.lognormal(0.0, 0.15))

    def _move(self, m: Mover, dest: Loc) -> Proc:
        dist = self.layout.travel(m.loc, dest)
        dt = dist / m.speed
        m.leg = (m.loc, dest, self.env.now, self.env.now + dt)
        yield self.env.timeout(dt)
        m.loc, m.leg = dest, None
        m.travel_m += dist
        if m.kind == "picker":
            self.picker_travel_m += dist

    def _start(self, m: Mover, task: str) -> None:
        m.task_start, m.task = self.env.now, task

    def _finish(self, m: Mover) -> None:
        if m.task_start is not None:
            m.busy_s += self.env.now - m.task_start
        m.task_start, m.task = None, ""

    def _lift(self, level: int) -> float:
        return 2 * level * self.layout.lift_s_per_level

    def _take_door(self, truck: TruckState) -> Proc:
        truck.arrived_at = self.env.now
        granted = self.env.event()
        self.door_queue.append((truck, granted))
        self._dispatch_doors()
        door = yield granted
        if self.door_holder[door] is not None:
            self.violations.append(f"door {door} double-booked")
        self.door_holder[door] = truck.appt.id
        truck.door, truck.door_at = door, self.env.now
        self.door_since[door] = self.env.now
        self.door_waits.append(self.env.now - (truck.arrived_at or 0))

    def _free_door(self, truck: TruckState) -> None:
        assert truck.door is not None
        self.door_busy_s += self.env.now - self.door_since.pop(truck.door)
        self.door_holder[truck.door] = None
        self.free_doors.append(truck.door)
        self.free_doors.sort()
        self._dispatch_doors()

    def _dispatch_doors(self) -> None:
        while self.free_doors and self.door_queue:
            k = 0
            if self.dock_policy == "cpsat" and len(self.door_queue) > len(self.free_doors):
                k = self._solver_choice()
            _, granted = self.door_queue.pop(k)
            granted.succeed(self.free_doors.pop(0))

    def _door_estimate(self, truck: TruckState) -> float:
        if truck.appt.direction is Direction.INBOUND:
            delivery = self.inbound.get(truck.appt.id)
            n = len(delivery.hus) if delivery else 0
            return n * self.t.unload_s_per_hu / max(1, self.layout.forklifts - 1)
        pallets = sum(
            max(1, math.ceil(len(s.order.lines) / self.t.lines_per_pallet)) for s in truck.orders
        )
        return pallets * self.t.load_s_per_pallet

    def dock_job(self, truck: TruckState) -> DockJob:
        if truck.appt.direction is Direction.INBOUND:
            due, weight = (truck.arrived_at or self.env.now) + 3 * 3600, INBOUND_WEIGHT
        else:
            planned = truck.appt.planned_departure_s or self.env.now
            due, weight = planned + self.t.on_time_tolerance_s, OUTBOUND_WEIGHT
        return DockJob(truck.appt.id, self.env.now, self._door_estimate(truck), due, weight)

    def _solver_choice(self) -> int:
        """Index in the queue of the truck the dock solver would serve first."""
        jobs = [self.dock_job(t) for t, _ in self.door_queue]
        free_at = [self.env.now] * len(self.free_doors)
        for d, holder in self.door_holder.items():
            if holder is not None:
                est = self.door_since[d] + self._door_estimate(self.trucks[holder])
                free_at.append(max(self.env.now, est))
        plan = schedule_docks(jobs, free_at, budget=0.5)
        self.counters["dock_solver_calls"] += 1
        first = min(jobs, key=lambda j: (plan[j.id].start_s, plan[j.id].door, j.id))
        return next(i for i, (t, _) in enumerate(self.door_queue) if t.appt.id == first.id)

    # -------------------------------------------------------------- processes
    def _inbound_truck(self, truck: TruckState) -> Proc:
        yield from self._arrive(truck)
        yield from self._take_door(truck)
        delivery = self.inbound.get(truck.appt.id)
        hus = delivery.hus if delivery else ()
        unloaded = [self.env.event() for _ in hus]
        for hu, ev in zip(hus, unloaded, strict=True):
            self.env.process(self._unload_putaway(hu, truck, ev))
        yield self.env.all_of(unloaded)
        truck.departed_at = self.env.now
        self.departed[truck.appt.id].succeed(self.env.now)
        self._free_door(truck)

    def _unload_putaway(self, hu: HandlingUnit, truck: TruckState, unloaded: simpy.Event) -> Proc:
        assert truck.door is not None
        fk: Mover = yield self.forklifts.get()
        self._start(fk, f"unload {truck.appt.id}")
        yield from self._move(fk, self.door_loc[truck.door])
        yield self.env.timeout(self.t.unload_s_per_hu * self._noise(fk))
        unloaded.succeed()
        target = self._putaway_bin(hu, truck.door)
        if target is None:
            self.counters["putaway_no_space"] += 1
        else:
            self.reserved.add(target.id)
            yield from self._move(fk, self.layout.bin_loc(target))
            yield self.env.timeout(self._lift(target.level))
            self.reserved.discard(target.id)
            self._place(StoredHu(hu.id, hu.product_id, hu.qty, target.id))
            self.counters["putaways"] += 1
        self._finish(fk)
        yield self.forklifts.put(fk)

    def _putaway_bin(self, hu: HandlingUnit, door: str) -> StorageBin | None:
        weight = self.products[hu.product_id].hu_weight_kg
        for b in self.bins_by_door[door]:
            if (
                self.bin_hu[b.id] is None
                and b.id not in self.reserved
                and b.max_weight_kg >= weight
            ):
                return b
        return None

    def _wave_release(self) -> Proc:
        pending = sorted(
            (s for s in self.orders.values() if not s.order.rush), key=lambda s: s.order.release_s
        )
        i = 0
        wave = 0
        while i < len(pending):
            batch = []
            while i < len(pending) and pending[i].order.release_s <= self.env.now:
                batch.append(pending[i])
                i += 1
            if batch:
                wave += 1
                self.counters["waves"] = wave
                for st in batch:
                    st.released_at = self.env.now
                by_id = {st.order.id: st for st in batch}
                requests = [
                    PickRequest(st.order.id, len(st.order.lines), self._likely_bins(st))
                    for st in batch
                ]
                for group in self.batcher(self.layout, requests):
                    self.counters["pick_tours"] += 1
                    self.env.process(self._pick_tour([by_id[i] for i in group]))
            yield self.env.timeout(self.t.wave_interval_s)

    def _rush_release(self, st: OrderState) -> Proc:
        yield self.env.timeout(max(0.0, st.order.release_s - self.env.now))
        st.released_at = self.env.now
        self.counters["pick_tours"] += 1
        yield from self._pick_tour([st])

    def _likely_bins(self, st: OrderState) -> tuple[StorageBin, ...]:
        """Bins the allocation would use now (smallest handling unit first), without reserving."""
        out = []
        for line in st.order.lines:
            held = [h for b in self.stock[line.product_id] if (h := self.bin_hu[b]) and h.qty > 0]
            if held:
                out.append(self.bins[min(held, key=lambda h: (h.qty, h.bin_id)).bin_id])
        return tuple(out)

    def _allocate(self, st: OrderState) -> dict[str, list[tuple[str, int]]]:
        """Reserve stock per line, smallest handling units first. Returns bin -> [(line, qty)]."""
        plan: dict[str, list[tuple[str, int]]] = defaultdict(list)
        for line in st.order.lines:
            if line.id in self.picked_line_ids:
                self.violations.append(f"line {line.id} picked twice")
            self.picked_line_ids.add(line.id)
            need = line.qty
            candidates = sorted(
                (self.bin_hu[b] for b in self.stock[line.product_id]),
                key=lambda h: (h.qty if h else 0, h.bin_id if h else ""),
            )
            for hu in candidates:
                if need == 0:
                    break
                if hu is None or hu.qty == 0:
                    continue
                take = min(need, hu.qty)
                hu.qty -= take
                need -= take
                plan[hu.bin_id].append((line.id, take))
                if hu.qty < 0:
                    self.violations.append(f"negative stock in {hu.bin_id}")
            if need:
                st.short_units += need
                self.counters["short_units"] += need
            if need < line.qty:
                st.picked_lines += 1
        return plan

    def _pick_tour(self, group: list[OrderState]) -> Proc:
        """One picker tour for one or more orders, then packing of each order."""
        pk: Mover = yield self.pickers.get()
        self._start(pk, "pick " + ",".join(st.order.id for st in group))
        plan: dict[str, list[tuple[str, int]]] = defaultdict(list)
        for st in group:
            for bin_id, entries in self._allocate(st).items():
                plan[bin_id].extend(entries)
        route = self.sequencer(self.layout, [self.bins[b] for b in plan])
        for b in route:
            yield from self._move(pk, self.layout.bin_loc(b))
            entries = plan[b.id]
            units = sum(q for _, q in entries)
            yield self.env.timeout(
                (len(entries) * self.t.pick_s_per_line + units * self.t.pick_s_per_unit)
                * self._noise(pk)
                + self._lift(b.level)
            )
            hu = self.bin_hu[b.id]
            if hu is not None and hu.qty == 0:
                self._clear(b.id)
        yield from self._move(pk, self.layout.pack_station)
        for st in group:
            yield self.env.timeout(self.t.pack_s_per_order * self._noise(pk))
            self.picked_lines += st.picked_lines
            st.staged_at = self.env.now
            st.staged.succeed()
        self._finish(pk)
        yield self.pickers.put(pk)

    def _outbound_truck(self, truck: TruckState) -> Proc:
        yield from self._arrive(truck)
        yield from self._take_door(truck)
        loads = [self.env.process(self._load_order(st, truck)) for st in truck.orders]
        if loads:
            yield self.env.all_of(loads)
        planned = truck.appt.planned_departure_s or self.env.now
        yield self.env.timeout(max(0.0, planned - self.t.outbound_leave_early_s - self.env.now))
        truck.departed_at = self.env.now
        self.departed[truck.appt.id].succeed(self.env.now)
        on_time = self.env.now <= planned + self.t.on_time_tolerance_s
        for st in truck.orders:
            st.on_time = on_time
        self._free_door(truck)

    def _load_order(self, st: OrderState, truck: TruckState) -> Proc:
        assert truck.door is not None
        yield st.staged
        fk: Mover = yield self.forklifts.get()
        self._start(fk, f"load {st.order.id}")
        yield from self._move(fk, self.layout.pack_station)
        yield from self._move(fk, self.door_loc[truck.door])
        pallets = max(1, math.ceil(len(st.order.lines) / self.t.lines_per_pallet))
        yield self.env.timeout(pallets * self.t.load_s_per_pallet * self._noise(fk))
        st.loaded_at = self.env.now
        self.loaded_times.append(self.env.now)
        self._finish(fk)
        yield self.forklifts.put(fk)

    def _breakdown(self, at: float, duration: float) -> Proc:
        yield self.env.timeout(max(0.0, at - self.env.now))
        fk: Mover = yield self.forklifts.get()
        fk.down = True
        self.counters["forklift_down_s"] += duration
        yield self.env.timeout(duration)
        fk.down = False
        yield self.forklifts.put(fk)

    def _sampler(self) -> Proc:
        while True:
            self.samples.append(self.sample())
            if self.env.now >= self.horizon:
                return
            yield self.env.timeout(self.t.kpi_interval_s)

    # ------------------------------------------------------------------- KPIs
    def sample(self) -> KpiSample:
        now = self.env.now
        decided = [s for s in self.orders.values() if s.on_time is not None]
        released_open = [
            s for s in self.orders.values() if s.released_at is not None and s.loaded_at is None
        ]
        n_fl = sum(1 for m in self.movers if m.kind == "forklift")
        fl_busy = sum(
            m.busy_s + ((now - m.task_start) if m.task_start is not None else 0.0)
            for m in self.movers
            if m.kind == "forklift"
        )
        door_busy = self.door_busy_s + sum(now - t for t in self.door_since.values())
        values: dict[str, float | None] = {
            "orders_per_hour": float(sum(1 for t in self.loaded_times if now - 3600 < t <= now)),
            "on_time_pct": (100.0 * sum(1 for s in decided if s.on_time) / len(decided))
            if decided
            else None,
            "avg_pick_travel_m": (self.picker_travel_m / self.picked_lines)
            if self.picked_lines
            else None,
            "dock_wait_min": (sum(self.door_waits) / len(self.door_waits) / 60)
            if self.door_waits
            else None,
            "dock_util_pct": (100.0 * door_busy / (len(self.door_ids) * now)) if now > 0 else None,
            "forklift_util_pct": (100.0 * fl_busy / (n_fl * now)) if now > 0 and n_fl else None,
            "backlog_lines": float(sum(len(s.order.lines) for s in released_open)),
        }
        assert set(values) == set(KPI_NAMES)
        return KpiSample(t_s=now, values=values)

    # -------------------------------------------------------------------- run
    def _arrive(self, truck: TruckState) -> Proc:
        aid = truck.appt.id
        while True:
            changed = self.arrival_changed.setdefault(aid, self.env.event())
            event = self.arrival_events.get(aid)
            if aid in self.arrival_at or event is None:
                target = self.arrival_at.get(aid, truck.appt.arrival_s)
                arrived: simpy.Event = self.env.timeout(max(0.0, target - self.env.now))
            else:
                arrived = event
            yield self.env.any_of([arrived, changed])
            if not changed.triggered:
                return
            del self.arrival_changed[aid]

    # ---------------------------------------------------- changes during the day
    def expected_arrival(self, appt_id: str) -> float | None:
        """Known arrival time, or None while it depends on a truck still on the road."""
        if appt_id in self.arrival_at:
            return self.arrival_at[appt_id]
        if appt_id in self.arrival_events:
            return None
        return self.trucks[appt_id].appt.arrival_s

    def set_arrival(self, appt_id: str, at_s: float) -> None:
        if self.trucks[appt_id].arrived_at is not None:
            raise ValueError(f"{appt_id} has already arrived")
        self.arrival_at[appt_id] = at_s
        ev = self.arrival_changed.get(appt_id)
        if ev is not None and not ev.triggered:
            ev.succeed()

    def add_forklift(self) -> str:
        n = sum(1 for m in self.movers if m.kind == "forklift") + 1
        m = Mover(
            f"FL{n}",
            "forklift",
            self.layout.forklift_speed,
            self.layout.pack_station,
            stream(self.data.seed, f"FL{n}"),
        )
        m.busy_s = 0.0
        self.movers.append(m)
        self.forklifts.put(m)
        self.counters["extra_forklifts"] += 1
        return m.id

    def break_forklift(self, duration_s: float) -> None:
        self.env.process(self._breakdown(self.env.now, duration_s))

    def run(self) -> HubResult:
        """Run the hub alone until every truck has left."""
        self.start()
        self.env.run(until=self.env.any_of([self.done, self.sampler]))
        return self.finish()

    def start(self) -> None:
        """Create all processes without running the clock (used when the network shares it)."""
        self.departed = {a: self.env.event() for a in self.trucks}
        for truck in self.trucks.values():
            proc = (
                self._inbound_truck
                if truck.appt.direction is Direction.INBOUND
                else self._outbound_truck
            )
            self.env.process(proc(truck))
        self.env.process(self._wave_release())
        for st in self.orders.values():
            if st.order.rush:
                self.env.process(self._rush_release(st))
        for d in self.data.disruptions:
            if d.kind is DisruptionKind.FORKLIFT_BREAKDOWN:
                self.env.process(self._breakdown(d.at_s, d.duration_s))
        self.sampler = self.env.process(self._sampler())
        self.done = self.env.process(self._watch_trucks())

    def finish(self) -> HubResult:
        self.samples.append(self.sample())
        return self._result()

    def _watch_trucks(self) -> Proc:
        """Ends the day once every truck has left."""
        while any(t.departed_at is None for t in self.trucks.values()):
            yield self.env.timeout(60)

    def _result(self) -> HubResult:
        end = self.env.now
        decided = [s for s in self.orders.values() if s.on_time is not None]
        n_fl = sum(1 for m in self.movers if m.kind == "forklift")
        n_pk = len(self.movers) - n_fl
        shift = self.layout.shift_seconds
        span = max(end, shift)
        final: dict[str, float | None] = {
            "orders": float(len(self.orders)),
            "order_lines": float(sum(len(s.order.lines) for s in self.orders.values())),
            "orders_loaded": float(sum(1 for s in self.orders.values() if s.loaded_at is not None)),
            "on_time_pct": (100.0 * sum(1 for s in decided if s.on_time) / len(decided))
            if decided
            else None,
            "avg_pick_travel_m": (self.picker_travel_m / self.picked_lines)
            if self.picked_lines
            else None,
            "picker_travel_km": self.picker_travel_m / 1000,
            "dock_wait_min": (sum(self.door_waits) / len(self.door_waits) / 60)
            if self.door_waits
            else None,
            "dock_util_pct": 100.0 * self.door_busy_s / (len(self.door_ids) * span),
            "forklift_util_pct": 100.0
            * sum(m.busy_s for m in self.movers if m.kind == "forklift")
            / (n_fl * span),
            "picker_util_pct": 100.0
            * sum(m.busy_s for m in self.movers if m.kind == "picker")
            / (n_pk * span),
            "short_units": self.counters["short_units"],
            "last_departure_s": max((t.departed_at or 0.0) for t in self.trucks.values()),
        }
        return HubResult(
            seed=self.data.seed,
            day=self.data.day,
            end_s=end,
            samples=self.samples,
            final=final,
            orders=list(self.orders.values()),
            trucks=list(self.trucks.values()),
            violations=self.violations + self._final_checks(),
            counters=dict(self.counters),
        )

    def _final_checks(self) -> list[str]:
        out = []
        for b, hu in self.bin_hu.items():
            if hu is not None and hu.qty < 0:
                out.append(f"negative stock in {b}")
        unpicked = [s.order.id for s in self.orders.values() if s.staged_at is None]
        if unpicked:
            out.append(f"{len(unpicked)} orders never picked")
        return out


def run_hub(layout: Layout, data: Dataset, **kwargs: Any) -> HubResult:
    return HubSim(layout, data, **kwargs).run()
