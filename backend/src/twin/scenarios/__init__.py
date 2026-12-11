"""Scenarios: run a day with a list of changes, store the result, compare scenarios.

A scenario is fully described by (seed, day, changes). Running the same spec
twice gives the same numbers, so a scenario id always means one result.
`compare` returns differences and percentages already computed, so the agent
never has to do arithmetic.
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from twin.datagen import DemandConfig, make_dataset
from twin.datagen.deliveries import make_deliveries
from twin.domain import Dataset, DeliveryStop, Direction, DisruptionKind
from twin.layout import Layout, load_layout
from twin.network import Network, load_network
from twin.sim.changes import Change
from twin.sim.tower import DayResult, TowerSim

ROOT = Path(__file__).resolve().parents[4]

# KPIs shown in comparisons: name -> (label, unit, higher is better)
KPIS: dict[str, tuple[str, str, bool]] = {
    "on_time_pct": ("Hub orders on time", "%", True),
    "orders_late": ("Hub orders late", "orders", False),
    "trucks_late": ("Outbound trucks late", "trucks", False),
    "dock_wait_min": ("Average dock waiting", "min", False),
    "avg_pick_travel_m": ("Pick travel per line", "m", False),
    "forklift_util_pct": ("Forklift utilization", "%", False),
    "delivery_on_time_pct": ("Customer stops on time", "%", True),
    "delivery_late_min": ("Late minutes at customers", "min", False),
    "fleet_km": ("Fleet kilometres", "km", False),
    "linehauls_late": ("Linehauls late at depot", "trucks", False),
    "spare_trucks": ("Spare trucks booked", "trucks", False),
}


class ScenarioSpec(BaseModel):
    model_config = ConfigDict(frozen=True)

    seed: int
    day: int = 1
    changes: tuple[Change, ...] = ()
    disruptions: bool = True
    known_at: float | None = Field(
        default=None,
        description=(
            "Forecast as seen at this time: late trucks and breakdowns announced later are "
            "left out. None replays everything the generated day holds."
        ),
    )

    @property
    def id(self) -> str:
        # known_at is left out when unset, so ids from before the field existed still hold.
        skip = {"known_at"} if self.known_at is None else set()
        raw = self.model_dump_json(exclude=skip).encode()
        return "S-" + hashlib.sha1(raw).hexdigest()[:8]

    def with_change(self, *changes: Change) -> ScenarioSpec:
        return self.model_copy(update={"changes": (*self.changes, *changes)})


@dataclass
class TruckOutcome:
    id: str
    site: str
    direction: str
    planned_arrival_s: float
    arrived_s: float | None
    planned_departure_s: float | None
    departed_s: float | None
    orders: int
    late_orders: int


@dataclass
class ScenarioResult:
    id: str
    spec: ScenarioSpec
    kpis: dict[str, float | None]
    trucks: list[TruckOutcome]
    applied: list[tuple[str, str]]  # change description, outcome
    samples: list[dict[str, Any]] = field(default_factory=list)


@lru_cache(maxsize=1)
def static() -> tuple[Layout, Network]:
    return (
        load_layout(ROOT / "config" / "warehouse.yaml"),
        load_network(ROOT / "config" / "network.yaml", ROOT / "data" / "road_matrix.json"),
    )


HIDEABLE = (DisruptionKind.LATE_TRUCK, DisruptionKind.FORKLIFT_BREAKDOWN)


@lru_cache(maxsize=16)
def day_inputs(
    seed: int, day: int, disruptions: bool, known_at: float | None = None
) -> tuple[Dataset, list[DeliveryStop]]:
    layout, network = static()
    cfg = DemandConfig(disruptions=disruptions)
    data = make_dataset(seed, layout, day=day, cfg=cfg)
    if disruptions and known_at is not None:
        data = _as_known_at(data, known_at)
    return data, make_deliveries(seed, day, network, cfg)


def _as_known_at(data: Dataset, known_at: float) -> Dataset:
    """The day as a dispatcher could plan it at `known_at`.

    A late truck nobody has announced yet is expected on time, and a forklift breakdown
    that has not happened is not planned for. Orders not received yet stay in: they stand
    for the order forecast, and a rush order is one of them.
    """
    hidden = [d for d in data.disruptions if d.at_s > known_at and d.kind in HIDEABLE]
    if not hidden:
        return data
    planned = {
        a.id: a
        for a in make_dataset(
            data.seed, static()[0], day=data.day, cfg=DemandConfig(disruptions=False)
        ).appointments
    }
    late = {d.target_id for d in hidden if d.kind is DisruptionKind.LATE_TRUCK}
    appts = [planned[a.id] if a.id in late else a for a in data.appointments]
    return data.model_copy(
        update={
            "appointments": tuple(sorted(appts, key=lambda a: a.arrival_s)),
            "disruptions": tuple(d for d in data.disruptions if d not in hidden),
        }
    )


def build(spec: ScenarioSpec) -> TowerSim:
    layout, network = static()
    data, deliveries = day_inputs(spec.seed, spec.day, spec.disruptions, spec.known_at)
    return TowerSim(layout, network, data, deliveries, changes=spec.changes)


def summarize(spec: ScenarioSpec, r: DayResult) -> ScenarioResult:
    trucks = []
    for t in r.hub.trucks:
        late = sum(1 for s in t.orders if s.on_time is False)
        trucks.append(
            TruckOutcome(
                t.appt.id,
                t.appt.site_id,
                t.appt.direction.value,
                t.appt.planned_arrival_s,
                t.arrived_at,
                t.appt.planned_departure_s,
                t.departed_at,
                len(t.orders),
                late,
            )
        )
    h, n = r.hub.final, r.network.final
    outbound = [t for t in trucks if t.direction == Direction.OUTBOUND.value]
    kpis: dict[str, float | None] = {
        "on_time_pct": h["on_time_pct"],
        "orders_late": float(sum(t.late_orders for t in outbound)),
        "trucks_late": float(sum(1 for t in outbound if t.late_orders)),
        "dock_wait_min": h["dock_wait_min"],
        "avg_pick_travel_m": h["avg_pick_travel_m"],
        "forklift_util_pct": h["forklift_util_pct"],
        "delivery_on_time_pct": n["delivery_on_time_pct"],
        "delivery_late_min": n["delivery_late_min"],
        "fleet_km": (n["delivery_km"] or 0.0) + (n["linehaul_km"] or 0.0),
        "linehauls_late": n["linehauls_late"],
        "spare_trucks": n["spare_trucks"],
    }
    samples = [{"t_s": s.t_s, **s.values} for s in r.hub.samples]
    return ScenarioResult(
        spec.id, spec, kpis, trucks, [(c.describe(), o) for c, o in r.applied], samples
    )


def run_scenario(spec: ScenarioSpec) -> ScenarioResult:
    return summarize(spec, build(spec).run())


def run_many(specs: Sequence[ScenarioSpec], workers: int | None = None) -> list[ScenarioResult]:
    """Run scenarios in a process pool (2 workers by default, for an 8 GB laptop)."""
    workers = workers or int(os.environ.get("SCENARIO_WORKERS", "2"))
    if len(specs) <= 1 or workers <= 1:
        return [run_scenario(s) for s in specs]
    with ProcessPoolExecutor(min(workers, len(specs))) as pool:
        return list(pool.map(run_scenario, specs))


def _round(x: float | None, unit: str) -> float | None:
    if x is None:
        return None
    return round(x, 0 if unit == "orders" or unit == "trucks" else 1)


def compare(results: Sequence[ScenarioResult], baseline_id: str) -> dict[str, Any]:
    """KPI table with differences against the baseline, already computed and rounded."""
    base = next(r for r in results if r.id == baseline_id)
    rows = []
    for key, (label, unit, higher_better) in KPIS.items():
        b = base.kpis.get(key)
        row: dict[str, Any] = {"kpi": key, "label": label, "unit": unit, "values": {}}
        for r in results:
            v = r.kpis.get(key)
            cell: dict[str, Any] = {"value": _round(v, unit)}
            if r.id != baseline_id and v is not None and b is not None:
                diff = v - b
                cell["diff"] = _round(diff, unit)
                cell["diff_pct"] = round(100 * diff / b, 1) if b else None
                cell["better"] = (diff > 1e-9) if higher_better else (diff < -1e-9)
            row["values"][r.id] = cell
        rows.append(row)
    return {"baseline": baseline_id, "scenarios": [r.id for r in results], "rows": rows}


def score(r: ScenarioResult) -> tuple[float, ...]:
    """Ranking used to recommend a scenario: late hub orders, late customer stops, then cost."""
    k = r.kpis
    return (
        k["orders_late"] or 0.0,
        k["delivery_late_min"] or 0.0,
        k["spare_trucks"] or 0.0,
        k["fleet_km"] or 0.0,
    )
