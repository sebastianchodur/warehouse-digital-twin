"""Postgres schema (SQLAlchemy 2.0). Migrations live in alembic/versions."""

from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Integer, String, func
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class Warehouse(Base):
    __tablename__ = "warehouse"
    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    shift_seconds: Mapped[float] = mapped_column(Float)


class StorageType(Base):
    __tablename__ = "storage_type"
    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    name: Mapped[str] = mapped_column(String(100))


class StorageBin(Base):
    __tablename__ = "storage_bin"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    warehouse_id: Mapped[str] = mapped_column(ForeignKey("warehouse.id"))
    storage_type: Mapped[str] = mapped_column(ForeignKey("storage_type.id"))
    aisle: Mapped[int] = mapped_column(Integer)
    side: Mapped[str] = mapped_column(String(1))
    bay: Mapped[int] = mapped_column(Integer)
    level: Mapped[int] = mapped_column(Integer)
    x: Mapped[float] = mapped_column(Float)
    y: Mapped[float] = mapped_column(Float)
    max_weight_kg: Mapped[float] = mapped_column(Float)


class DockDoor(Base):
    __tablename__ = "dock_door"
    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    warehouse_id: Mapped[str] = mapped_column(ForeignKey("warehouse.id"))
    x: Mapped[float] = mapped_column(Float)
    y: Mapped[float] = mapped_column(Float)


class Resource(Base):
    __tablename__ = "resource"
    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    warehouse_id: Mapped[str] = mapped_column(ForeignKey("warehouse.id"))
    kind: Mapped[str] = mapped_column(String(16))
    speed_mps: Mapped[float] = mapped_column(Float)


class Product(Base):
    __tablename__ = "product"
    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    family: Mapped[int] = mapped_column(Integer)
    abc: Mapped[str] = mapped_column(String(1))
    unit_weight_kg: Mapped[float] = mapped_column(Float)
    units_per_hu: Mapped[int] = mapped_column(Integer)
    length_m: Mapped[float] = mapped_column(Float)
    width_m: Mapped[float] = mapped_column(Float)
    height_m: Mapped[float] = mapped_column(Float)
    lines_per_day: Mapped[float] = mapped_column(Float)
    catalog_seed: Mapped[int] = mapped_column(Integer)


class SimRun(Base):
    __tablename__ = "sim_run"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    kind: Mapped[str] = mapped_column(String(32))
    warehouse_id: Mapped[str] = mapped_column(ForeignKey("warehouse.id"))
    seed: Mapped[int] = mapped_column(Integer)
    day: Mapped[int] = mapped_column(Integer)
    label: Mapped[str] = mapped_column(String(200), default="")
    final: Mapped[dict[str, float | None]] = mapped_column(JSON)
    violations: Mapped[int] = mapped_column(Integer)
    wall_ms: Mapped[float] = mapped_column(Float)


class KpiSample(Base):
    __tablename__ = "kpi_sample"
    run_id: Mapped[int] = mapped_column(
        ForeignKey("sim_run.id", ondelete="CASCADE"), primary_key=True
    )
    t_s: Mapped[float] = mapped_column(Float, primary_key=True)
    orders_per_hour: Mapped[float | None] = mapped_column(Float)
    on_time_pct: Mapped[float | None] = mapped_column(Float)
    avg_pick_travel_m: Mapped[float | None] = mapped_column(Float)
    dock_wait_min: Mapped[float | None] = mapped_column(Float)
    dock_util_pct: Mapped[float | None] = mapped_column(Float)
    forklift_util_pct: Mapped[float | None] = mapped_column(Float)
    backlog_lines: Mapped[float | None] = mapped_column(Float)


class OrderOutcome(Base):
    __tablename__ = "order_outcome"
    run_id: Mapped[int] = mapped_column(
        ForeignKey("sim_run.id", ondelete="CASCADE"), primary_key=True
    )
    order_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    appointment_id: Mapped[str] = mapped_column(String(32))
    rush: Mapped[bool] = mapped_column(Boolean)
    lines: Mapped[int] = mapped_column(Integer)
    release_s: Mapped[float] = mapped_column(Float)
    staged_s: Mapped[float | None] = mapped_column(Float)
    loaded_s: Mapped[float | None] = mapped_column(Float)
    on_time: Mapped[bool | None] = mapped_column(Boolean)
    short_units: Mapped[int] = mapped_column(Integer)


class TruckOutcome(Base):
    __tablename__ = "truck_outcome"
    run_id: Mapped[int] = mapped_column(
        ForeignKey("sim_run.id", ondelete="CASCADE"), primary_key=True
    )
    appointment_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    direction: Mapped[str] = mapped_column(String(8))
    carrier: Mapped[str] = mapped_column(String(64))
    site_id: Mapped[str] = mapped_column(String(32))
    planned_arrival_s: Mapped[float] = mapped_column(Float)
    arrival_s: Mapped[float | None] = mapped_column(Float)
    door: Mapped[str | None] = mapped_column(String(16))
    door_s: Mapped[float | None] = mapped_column(Float)
    planned_departure_s: Mapped[float | None] = mapped_column(Float)
    departed_s: Mapped[float | None] = mapped_column(Float)


class AgentTrace(Base):
    """One model call, tool call or number check of the dispatcher agent."""

    __tablename__ = "agent_trace"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    conversation: Mapped[str] = mapped_column(String(16), index=True)
    step: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(8))
    name: Mapped[str] = mapped_column(String(64))
    input: Mapped[dict] = mapped_column(JSON)  # type: ignore[type-arg]
    output: Mapped[dict] = mapped_column(JSON)  # type: ignore[type-arg]
    latency_ms: Mapped[float] = mapped_column(Float)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cache_read_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cache_write_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    created: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ActionRecord(Base):
    """A dispatcher action: proposed by the agent, approved or rejected by a person."""

    __tablename__ = "action"
    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    scenario_id: Mapped[str] = mapped_column(String(16))
    changes: Mapped[list] = mapped_column(JSON)  # type: ignore[type-arg]
    rationale: Mapped[str] = mapped_column(String(1000))
    before: Mapped[dict] = mapped_column(JSON)  # type: ignore[type-arg]
    after: Mapped[dict] = mapped_column(JSON)  # type: ignore[type-arg]
    status: Mapped[str] = mapped_column(String(10))
    updated: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class ScenarioRecord(Base):
    """A scenario run: seed, day, changes and final KPIs."""

    __tablename__ = "scenario"
    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    seed: Mapped[int] = mapped_column(Integer)
    day: Mapped[int] = mapped_column(Integer)
    changes: Mapped[list] = mapped_column(JSON)  # type: ignore[type-arg]
    kpis: Mapped[dict] = mapped_column(JSON)  # type: ignore[type-arg]
    created: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
