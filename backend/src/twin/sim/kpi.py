"""KPI names and samples. Definitions are in docs/PLAN.md, section 3.4."""

from pydantic import BaseModel

KPI_NAMES = (
    "orders_per_hour",
    "on_time_pct",
    "avg_pick_travel_m",
    "dock_wait_min",
    "dock_util_pct",
    "forklift_util_pct",
    "backlog_lines",
)


class KpiSample(BaseModel):
    t_s: float
    values: dict[str, float | None]
