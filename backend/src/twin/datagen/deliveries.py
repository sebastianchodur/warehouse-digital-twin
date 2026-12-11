"""Customer deliveries from the depots.

A depot delivers today what the hub shipped to it yesterday, so the stops of
day d are the orders of day d-1 grouped by customer. Each customer is located
in one real town of its depot and has a fixed delivery time window.
"""

import math
from collections import defaultdict

from twin.datagen import (
    DemandConfig,
    make_customers,
    make_orders,
    make_outbound_appointments,
    make_products,
)
from twin.domain import Customer, DeliveryStop, OutboundOrder, OutboundOrderLine, Product
from twin.load import pallets as pallet_places
from twin.network import Network
from twin.rng import stream

HOUR = 3600.0
# Delivery windows, seconds from 06:00: 07:30-11:00, 08:00-12:00, 10:00-14:00, 07:00-16:00.
WINDOWS = (
    (1.5 * HOUR, 5 * HOUR),
    (2 * HOUR, 6 * HOUR),
    (4 * HOUR, 8 * HOUR),
    (1 * HOUR, 10 * HOUR),
)


def customer_pallets(lines: list[OutboundOrderLine], products: dict[str, Product]) -> int:
    """Pallets for one customer delivery: the customer's goods on whole pallets."""
    return max(1, math.ceil(pallet_places(lines, products) - 1e-9))


def customer_nodes(customers: tuple[Customer, ...], network: Network) -> dict[str, str]:
    """Customer -> town node. Customers of a depot take its towns in config order."""
    seen: dict[str, int] = defaultdict(int)
    out = {}
    for c in customers:
        towns = network.towns[c.site_id]
        out[c.id] = towns[seen[c.site_id] % len(towns)]
        seen[c.site_id] += 1
    return out


def customer_windows(seed: int, customers: tuple[Customer, ...]) -> dict[str, tuple[float, float]]:
    rng = stream(seed, "delivery-windows")
    return {c.id: WINDOWS[int(rng.integers(0, len(WINDOWS)))] for c in customers}


def previous_day_orders(
    seed: int, day: int, cfg: DemandConfig | None = None
) -> list[OutboundOrder]:
    """The orders the hub shipped yesterday; the depots deliver them today."""
    cfg = cfg or DemandConfig()
    products = make_products(seed, cfg)
    customers = make_customers(seed, cfg)
    return make_orders(
        seed, day - 1, products, customers, make_outbound_appointments(seed, day - 1), cfg
    )


def make_deliveries(
    seed: int, day: int, network: Network, cfg: DemandConfig | None = None
) -> list[DeliveryStop]:
    cfg = cfg or DemandConfig()
    customers = make_customers(seed, cfg)
    products = {p.id: p for p in make_products(seed, cfg)}
    orders = previous_day_orders(seed, day, cfg)
    nodes = customer_nodes(customers, network)
    windows = customer_windows(seed, customers)
    site = {c.id: c.site_id for c in customers}
    lines: dict[str, list[OutboundOrderLine]] = defaultdict(list)
    booked: dict[str, float] = {}
    for o in orders:
        lines[o.customer_id].extend(o.lines)
        booked[o.customer_id] = min(booked.get(o.customer_id, math.inf), o.release_s)
    stops = []
    for cid in sorted(lines):
        start, end = windows[cid]
        stops.append(
            DeliveryStop(
                id=f"S{day}-{cid}",
                customer_id=cid,
                node_id=nodes[cid],
                depot=site[cid],
                pallets=customer_pallets(lines[cid], products),
                window_start_s=start,
                window_end_s=end,
                booked_s=booked[cid],
            )
        )
    return stops
