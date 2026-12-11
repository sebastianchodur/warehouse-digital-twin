"""The live day: one control-tower simulation advanced against the wall clock.

The live state is a scenario spec (seed, day, changes) plus the current time.
Adding a change (an injected disruption or an approved action) rebuilds the
day by replay up to now, which takes a fraction of a second and guarantees that
the live day is exactly the scenario the agent compared.
"""

from __future__ import annotations

import threading
from typing import Any

from twin.domain import Direction, DisruptionKind
from twin.network import point_along
from twin.scenarios import ScenarioSpec, build, static
from twin.sim.changes import DISRUPTIONS, Change
from twin.sim.tower import TowerSim

DEMO_SEED = 15  # the day with a truck to Banska Bystrica 2.8 hours late
SPEEDS = (10, 60, 300)


def clock(t_s: float | None) -> str | None:
    """Seconds from 06:00 as HH:MM (24-hour clock, wraps after midnight)."""
    if t_s is None:
        return None
    minutes = round(t_s / 60) + 6 * 60
    return f"{(minutes // 60) % 24:02d}:{minutes % 60:02d}"


class LiveTower:
    def __init__(self, seed: int = DEMO_SEED, day: int = 1, start_s: float = 0.0) -> None:
        self.lock = threading.RLock()
        self.speed = 60
        self.playing = False
        self.version = 0
        self.spec = ScenarioSpec(seed=seed, day=day)
        self.sim = self._replay(self.spec, start_s)

    # ------------------------------------------------------------------ time
    @staticmethod
    def _replay(spec: ScenarioSpec, t_s: float) -> TowerSim:
        sim = build(spec)
        sim.run_until(t_s)
        return sim

    @property
    def now(self) -> float:
        return float(self.sim.env.now)

    @property
    def end_s(self) -> float:
        return self.sim.hub.horizon

    def advance(self, dt_s: float) -> None:
        with self.lock:
            target = min(self.end_s, self.now + dt_s)
            if target > self.now:
                self.sim.run_until(target)

    def jump_to(self, t_s: float) -> None:
        with self.lock:
            if t_s < self.now:
                self.sim = self._replay(self.spec, t_s)
            else:
                self.sim.run_until(min(t_s, self.end_s))
            self.version += 1

    def next_disruption_s(self) -> float | None:
        times = [d.at_s for d in self.sim.hub.data.disruptions if d.at_s > self.now + 1]
        times += [c.at_s for c in self.spec.changes if c.kind in DISRUPTIONS and c.at_s > self.now]
        return min(times, default=None)

    def reset(self, seed: int | None = None) -> None:
        with self.lock:
            self.spec = ScenarioSpec(seed=seed or self.spec.seed, day=self.spec.day)
            self.sim = self._replay(self.spec, 0.0)
            self.version += 1

    # --------------------------------------------------------------- changes
    def add_changes(self, *changes: Change) -> list[tuple[str, str]]:
        """Apply changes from now on. Returns (description, outcome) per change."""
        with self.lock:
            now = self.now
            timed = tuple(c.model_copy(update={"at_s": now}) for c in changes)
            spec = self.spec.with_change(*timed)
            sim = self._replay(spec, now)
            # Changes at exactly `now` are applied when the clock moves on; apply them now.
            sim.env.run(until=now + 1e-3)
            outcomes = [(c.describe(), o) for c, o in sim.applied if c in timed]
            self.spec, self.sim = spec, sim
            self.version += 1
            return outcomes

    def known_at(self) -> float | None:
        """The forecast horizon of knowledge: when the latest disruption so far was announced.

        Disruptions announced after that are hidden from forecasts. None once every
        disruption of the day is known. Pinned to announcement times rather than to `now`,
        so a forecast stays the same scenario (and stays cached) while the clock runs.
        """
        times = [d.at_s for d in self.sim.hub.data.disruptions]
        if all(t <= self.now for t in times):
            return None
        return max((t for t in times if t <= self.now), default=-1.0)

    def forecast(self) -> ScenarioSpec:
        """The live day as far as the dispatcher knows it now, played to the end."""
        return self.spec.model_copy(update={"known_at": self.known_at()})

    def fork(self, *changes: Change) -> ScenarioSpec:
        """The forecast with extra changes from now on (not applied to the live day)."""
        now = self.now
        return self.forecast().with_change(*(c.model_copy(update={"at_s": now}) for c in changes))

    # ------------------------------------------------------------- read views
    def known_disruptions(self) -> list[dict[str, Any]]:
        hub = self.sim.hub
        out = []
        for d in hub.data.disruptions:
            if d.at_s > self.now:
                continue
            item: dict[str, Any] = {
                "id": d.id,
                "kind": d.kind.value,
                "known_since": clock(d.at_s),
                "target": d.target_id,
            }
            if d.kind is DisruptionKind.LATE_TRUCK:
                truck = hub.trucks[d.target_id]
                item |= {
                    "delay_min": round(d.duration_s / 60),
                    "planned_arrival": clock(truck.appt.planned_arrival_s),
                    "expected_arrival": clock(truck.appt.arrival_s),
                    "note": d.note,
                    "orders_on_truck": len(truck.orders),
                }
            elif d.kind is DisruptionKind.FORKLIFT_BREAKDOWN:
                item |= {"duration_min": round(d.duration_s / 60)}
            else:
                item |= {"note": d.note}
            out.append(item)
        for c in self.spec.changes:
            if c.kind in DISRUPTIONS and c.at_s <= self.now:
                out.append(
                    {
                        "id": f"INJ-{c.kind.value}-{round(c.at_s)}",
                        "kind": c.kind.value,
                        "known_since": clock(c.at_s),
                        "target": c.target,
                        "description": c.describe(),
                    }
                )
        return out

    def kpis(self) -> dict[str, Any]:
        hub = self.sim.hub.sample().values
        net = self.sim.net.sample()
        return {
            "as_of": clock(self.now),
            "hub": {k: (round(v, 1) if v is not None else None) for k, v in hub.items()},
            "network": {
                k: (round(v, 1) if isinstance(v, float) else v)
                for k, v in net.items()
                if k != "t_s"
            },
        }

    def trucks(self) -> list[dict[str, Any]]:
        hub, net = self.sim.hub, self.sim.net
        out = []
        for t in hub.trucks.values():
            aid = t.appt.id
            expected = self.known_arrival(aid)
            if t.departed_at is not None:
                status = "departed"
            elif t.door is not None:
                status = f"at door {t.door}"
            elif t.arrived_at is not None:
                status = "waiting for a door"
            else:
                status = "not arrived"
            run = next((r for r in net.runs if r.appt.id == aid and not r.replaced), None)
            out.append(
                {
                    "id": aid,
                    "direction": t.appt.direction.value,
                    "site": t.appt.site_id,
                    "vehicle": run.vehicle if run else None,
                    "planned_arrival": clock(t.appt.planned_arrival_s),
                    "expected_arrival": clock(expected)
                    if expected is not None
                    else "after the truck returns from the depot",
                    "arrived": clock(t.arrived_at),
                    "planned_departure": clock(t.appt.planned_departure_s),
                    "departed": clock(t.departed_at),
                    "status": status,
                    "orders": len(t.orders),
                    "orders_staged": sum(1 for s in t.orders if s.staged_at is not None),
                    "orders_loaded": sum(1 for s in t.orders if s.loaded_at is not None),
                }
            )
        return out

    def summary(self) -> dict[str, Any]:
        hub = self.sim.hub
        open_trucks = [t for t in self.trucks() if t["status"] != "departed"]
        forklifts = [m for m in hub.movers if m.kind == "forklift"]
        return {
            "scenario_id": self.spec.id,
            "time": clock(self.now),
            "trucks_not_departed": open_trucks,
            "forklifts": len(forklifts),
            "forklifts_down": sum(1 for m in forklifts if m.down),
            "pickers": sum(1 for m in hub.movers if m.kind == "picker"),
            "dock_doors": len(hub.door_ids),
            "dock_policy": hub.dock_policy,
            "applied_changes": [
                {"at": clock(c.at_s), "change": c.describe()} for c in self.spec.changes
            ],
            "vehicles_on_road": [
                {"id": v.id, "status": v.status}
                for v in self.sim.net.vehicles.values()
                if v.leg is not None
            ],
        }

    def known_arrival(self, appt_id: str) -> float | None:
        """Expected arrival as the dispatcher knows it now: a late truck in the day's data
        counts as on plan until its delay is announced."""
        hub = self.sim.hub
        expected = hub.expected_arrival(appt_id)
        if appt_id in hub.arrival_at or expected is None:
            return expected
        for d in hub.data.disruptions:
            if d.kind is DisruptionKind.LATE_TRUCK and d.target_id == appt_id and d.at_s > self.now:
                return hub.trucks[appt_id].appt.planned_arrival_s
        return expected

    def _late(self, v: Any) -> bool:
        """A vehicle is shown as late when its current job will miss its plan."""
        now, net = self.now, self.sim.net
        if v.kind == "delivery":
            if v.leg is None:
                return False
            node = v.leg[1]
            stop = next((s for s in net.deliveries if s.node_id == node), None)
            return stop is not None and v.leg[3] > stop.window_end_s
        for run in net.runs:
            if run.vehicle != v.id or run.arrived_depot_s is not None:
                continue
            if run.departed_hub_s is not None:
                eta = v.leg[3] if v.leg is not None else now
                return bool(eta > run.planned_arrival_depot_s + 1800)
            expected = self.known_arrival(run.appt.id)
            planned_dep = run.appt.planned_departure_s or 0.0
            return bool(
                (expected is not None and expected > run.appt.planned_arrival_s + 900)
                or now > planned_dep + 900
            )
        return False

    def kpi_history(self) -> dict[str, Any]:
        with self.lock:
            hub = [{"t_s": s.t_s, **s.values} for s in self.sim.hub.samples]
            return {"hub": hub, "network": list(self.sim.net.samples)}

    def frame(self) -> dict[str, Any]:
        """Positions for the UI: vehicles on the map, movers and doors in the hub."""
        with self.lock:
            now = self.now
            network = static()[1]
            vehicles = []
            for v in self.sim.net.vehicles.values():
                if v.leg is not None:
                    a, b, t0, t1 = v.leg
                    frac = (now - t0) / (t1 - t0) if t1 > t0 else 1.0
                    lat, lon = point_along(network.shape(a, b), frac)
                    moving = True
                else:
                    node = network.nodes[v.at]
                    lat, lon, moving = node.lat, node.lon, False
                vehicles.append(
                    {
                        "id": v.id,
                        "late": self._late(v),
                        "kind": v.kind,
                        "lat": round(lat, 5),
                        "lon": round(lon, 5),
                        "moving": moving,
                        "status": v.status,
                    }
                )
            layout = self.sim.hub.layout
            movers = []
            for m in self.sim.hub.movers:
                if m.leg is not None:
                    start, end, t0, t1 = m.leg
                    frac = (now - t0) / (t1 - t0) if t1 > t0 else 1.0
                    x, y = layout.point_on_path(start, end, frac)
                else:
                    x, y = m.loc.x, m.loc.y
                movers.append(
                    {
                        "id": m.id,
                        "kind": m.kind,
                        "x": round(x, 2),
                        "y": round(y, 2),
                        "busy": bool(m.task),
                        "down": m.down,
                    }
                )
            hub = self.sim.hub
            doors = [
                {
                    "id": d,
                    "truck": hub.door_holder[d],
                    "outbound": bool(
                        hub.door_holder[d]
                        and hub.trucks[hub.door_holder[d]].appt.direction  # type: ignore[index]
                        is Direction.OUTBOUND
                    ),
                }
                for d in hub.door_ids
            ]
            fill = {b: hu.product_id for b, hu in hub.bin_hu.items() if hu is not None}
            return {
                "t_s": now,
                "time": clock(now),
                "playing": self.playing,
                "speed": self.speed,
                "version": self.version,
                "scenario_id": self.spec.id,
                "vehicles": vehicles,
                "movers": movers,
                "doors": doors,
                "occupied_bins": len(fill),
                "kpis": self.kpis(),
                "trucks": self.trucks(),
                "disruptions": self.known_disruptions(),
            }
