"""Writes master data and simulation runs to Postgres."""

from sqlalchemy import Engine, delete
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from twin.db import models as m
from twin.domain import Dataset
from twin.layout import Layout
from twin.sim.hub import HubResult
from twin.sim.kpi import KPI_NAMES


def load_master(eng: Engine, layout: Layout, data: Dataset) -> None:
    """Replace the hub master data (layout, resources, product catalog)."""
    with Session(eng) as s, s.begin():
        s.execute(
            insert(m.Warehouse)
            .values(id=layout.warehouse_id, name=layout.name, shift_seconds=layout.shift_seconds)
            .on_conflict_do_update(index_elements=["id"], set_={"name": layout.name})
        )
        s.execute(
            insert(m.StorageType).values(id="RACK", name="Pallet rack").on_conflict_do_nothing()
        )
        for table in (m.StorageBin, m.DockDoor, m.Resource):
            s.execute(delete(table).where(table.warehouse_id == layout.warehouse_id))
        s.execute(delete(m.Product))
        s.execute(
            insert(m.StorageBin),
            [b.model_dump() | {"warehouse_id": layout.warehouse_id} for b in layout.bins],
        )
        s.execute(
            insert(m.DockDoor),
            [d.model_dump() | {"warehouse_id": layout.warehouse_id} for d in layout.doors],
        )
        resources = [
            {"id": f"FL{i + 1}", "kind": "forklift", "speed_mps": layout.forklift_speed}
            for i in range(layout.forklifts)
        ] + [
            {"id": f"PK{i + 1}", "kind": "picker", "speed_mps": layout.picker_speed}
            for i in range(layout.pickers)
        ]
        s.execute(
            insert(m.Resource), [r | {"warehouse_id": layout.warehouse_id} for r in resources]
        )
        s.execute(
            insert(m.Product),
            [p.model_dump(mode="json") | {"catalog_seed": data.seed} for p in data.products],
        )


def save_run(
    eng: Engine, layout: Layout, result: HubResult, *, wall_ms: float, label: str = ""
) -> int:
    with Session(eng) as s, s.begin():
        run = m.SimRun(
            kind="hub_day",
            warehouse_id=layout.warehouse_id,
            seed=result.seed,
            day=result.day,
            label=label,
            final=result.final,
            violations=len(result.violations),
            wall_ms=wall_ms,
        )
        s.add(run)
        s.flush()
        rid = run.id
        s.execute(
            insert(m.KpiSample),
            [
                {"run_id": rid, "t_s": x.t_s} | {k: x.values[k] for k in KPI_NAMES}
                for x in _dedupe(result)
            ],
        )
        s.execute(
            insert(m.OrderOutcome),
            [
                {
                    "run_id": rid,
                    "order_id": o.order.id,
                    "appointment_id": o.order.appointment_id,
                    "rush": o.order.rush,
                    "lines": len(o.order.lines),
                    "release_s": o.order.release_s,
                    "staged_s": o.staged_at,
                    "loaded_s": o.loaded_at,
                    "on_time": o.on_time,
                    "short_units": o.short_units,
                }
                for o in result.orders
            ],
        )
        s.execute(
            insert(m.TruckOutcome),
            [
                {
                    "run_id": rid,
                    "appointment_id": t.appt.id,
                    "direction": t.appt.direction.value,
                    "carrier": t.appt.carrier,
                    "site_id": t.appt.site_id,
                    "planned_arrival_s": t.appt.planned_arrival_s,
                    "arrival_s": t.arrived_at,
                    "door": t.door,
                    "door_s": t.door_at,
                    "planned_departure_s": t.appt.planned_departure_s,
                    "departed_s": t.departed_at,
                }
                for t in result.trucks
            ],
        )
    return rid


def _dedupe(result: HubResult) -> list:  # type: ignore[type-arg]
    """The last sample can share a timestamp with the regular one; keep the latest."""
    by_t = {x.t_s: x for x in result.samples}
    return [by_t[t] for t in sorted(by_t)]
