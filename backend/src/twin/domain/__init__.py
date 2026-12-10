"""Domain model with SAP EWM vocabulary. Pure data, no I/O.

Times are seconds from shift start (06:00). Distances are metres.
"""

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class AbcClass(StrEnum):
    A = "A"
    B = "B"
    C = "C"


class StorageType(Frozen):
    id: str
    name: str


class StorageBin(Frozen):
    id: str
    storage_type: str
    aisle: int = Field(ge=0)
    side: Literal["L", "R"]
    bay: int = Field(ge=0)
    level: int = Field(ge=0)
    x: float
    y: float
    max_weight_kg: float = Field(gt=0)


class DockDoor(Frozen):
    id: str
    x: float
    y: float


class Product(Frozen):
    id: str
    name: str
    family: int = Field(ge=0)
    abc: AbcClass
    unit_weight_kg: float = Field(gt=0)
    units_per_hu: int = Field(gt=0)
    length_m: float = Field(gt=0)
    width_m: float = Field(gt=0)
    height_m: float = Field(gt=0)
    lines_per_day: float = Field(ge=0, description="Expected order lines per day (velocity)")

    @property
    def hu_weight_kg(self) -> float:
        return self.unit_weight_kg * self.units_per_hu


class HandlingUnit(Frozen):
    id: str
    product_id: str
    qty: int = Field(gt=0)
    bin_id: str | None = None


class ResourceKind(StrEnum):
    FORKLIFT = "forklift"
    PICKER = "picker"


class Resource(Frozen):
    id: str
    kind: ResourceKind
    speed_mps: float = Field(gt=0)


class Direction(StrEnum):
    INBOUND = "inbound"
    OUTBOUND = "outbound"


class TruckAppointment(Frozen):
    id: str
    carrier: str
    direction: Direction
    site_id: str = Field(description="Origin for inbound, destination for outbound")
    planned_arrival_s: float
    arrival_s: float = Field(description="Actual arrival at the hub gate")
    planned_departure_s: float | None = None


class InboundDelivery(Frozen):
    id: str
    appointment_id: str
    hus: tuple[HandlingUnit, ...]


class OutboundOrderLine(Frozen):
    id: str
    product_id: str
    qty: int = Field(gt=0)


class OutboundOrder(Frozen):
    id: str
    customer_id: str
    appointment_id: str
    release_s: float
    rush: bool = False
    lines: tuple[OutboundOrderLine, ...]


class Customer(Frozen):
    id: str
    name: str
    site_id: str


class DisruptionKind(StrEnum):
    LATE_TRUCK = "late_truck"
    FORKLIFT_BREAKDOWN = "forklift_breakdown"
    RUSH_ORDER = "rush_order"


class Disruption(Frozen):
    id: str
    kind: DisruptionKind
    at_s: float
    target_id: str
    duration_s: float = 0.0
    note: str = ""


class Dataset(Frozen):
    """Everything exogenous for one simulated day, generated up front from a seed."""

    seed: int
    day: int
    products: tuple[Product, ...]
    customers: tuple[Customer, ...]
    initial_hus: tuple[HandlingUnit, ...]
    appointments: tuple[TruckAppointment, ...]
    inbound: tuple[InboundDelivery, ...]
    orders: tuple[OutboundOrder, ...]
    disruptions: tuple[Disruption, ...]


class DeliveryStop(Frozen):
    """One customer delivery from a depot: yesterday's orders for that customer."""

    id: str
    customer_id: str
    node_id: str
    depot: str
    pallets: int = Field(gt=0)
    window_start_s: float
    window_end_s: float
    booked_s: float = Field(
        description="Earliest order release; the booking-order baseline uses it"
    )
