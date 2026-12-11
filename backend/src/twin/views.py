"""Read-only views of a simulated day for the UI.

Two questions a planner asks every day:
  * what is on this truck? (`load`): the orders on a linehaul truck, or the
    customer stops and orders on a delivery truck;
  * what is in this warehouse? (`site`): stock at the hub and at each depot,
    now and as the simulation expects it at the end of the day, with gauges that
    say where something should be refilled.

Everything is counted from simulation state. Money values use the seeded list
prices from `make_prices` (synthetic, like the rest of the data).
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Iterable
from functools import cache
from typing import Any

from twin.datagen import DemandConfig, make_prices, make_products, mean_qty
from twin.datagen.deliveries import customer_nodes, customer_pallets, previous_day_orders
from twin.domain import Direction, OutboundOrder, OutboundOrderLine
from twin.live import clock
from twin.load import pallets as pallet_places
from twin.scenarios import ScenarioSpec, build, static
from twin.sim.hub import HubSim, OrderState, TruckState
from twin.sim.network import LinehaulRun
from twin.sim.tower import TowerSim

CFG = DemandConfig()
REORDER_COVER_DAYS = 1.0  # refill a product when its stock covers less than one day of demand
TARGET_COVER_DAYS = CFG.stock_cover_days  # the stock level the generator sizes the hub for
BIN_FILL_WATCH, BIN_FILL_ACT = 85.0, 95.0
TOMORROW_WATCH, TOMORROW_ACT = 85.0, 100.0
STATE_RANK = {"ok": 0, "watch": 1, "act": 2}

_end_cache: dict[str, TowerSim] = {}


def end_of_day(spec: ScenarioSpec) -> TowerSim:
    """The live scenario run to the end of the day (cached per scenario id)."""
    sim = _end_cache.get(spec.id)
    if sim is None:
        sim = build(spec)
        sim.run()
        if len(_end_cache) >= 4:
            _end_cache.pop(next(iter(_end_cache)))
        _end_cache[spec.id] = sim
    return sim


def _worst(states: Iterable[str]) -> str:
    return max(states, key=lambda s: STATE_RANK[s], default="ok")


def _gauge(label: str, value: float, unit: str, watch: float, act: float) -> dict[str, Any]:
    state = "act" if value >= act else "watch" if value >= watch else "ok"
    return {"label": label, "value": round(value, 1), "unit": unit, "state": state}


@cache
def prices(seed: int) -> dict[str, float]:
    """EUR per unit for every product of a seed."""
    return make_prices(seed, make_products(seed, CFG))


def _price(sim: TowerSim) -> dict[str, float]:
    return prices(sim.hub.data.seed)


def _eur(sim: TowerSim, o: OutboundOrder) -> float:
    pr = _price(sim)
    return sum(line.qty * pr[line.product_id] for line in o.lines)


# ----------------------------------------------------------------- orders
def _units(o: OutboundOrder) -> int:
    return sum(line.qty for line in o.lines)


def _kg(sim: TowerSim, o: OutboundOrder) -> float:
    products = sim.hub.products
    return sum(line.qty * products[line.product_id].unit_weight_kg for line in o.lines)


def _space(sim: TowerSim, o: OutboundOrder) -> float:
    """Pallet places the order takes on the truck; small orders share mixed pallets."""
    return pallet_places(o.lines, sim.hub.products)


def _order_status(st: OrderState, run: LinehaulRun | None) -> str:
    if run is not None and run.arrived_depot_s is not None:
        return "at depot"
    if run is not None and run.departed_hub_s is not None:
        return "on the road"
    if st.loaded_at is not None:
        return "loaded"
    if st.staged_at is not None:
        return "packed"
    if st.released_at is not None:
        return "picking"
    return "waiting for wave"


def _order_row(sim: TowerSim, st: OrderState, run: LinehaulRun | None) -> dict[str, Any]:
    o = sim.hub.data
    customer = next(c for c in o.customers if c.id == st.order.customer_id)
    return {
        "id": st.order.id,
        "customer": customer.name,
        "received": clock(st.order.release_s),
        "lines": len(st.order.lines),
        "units": _units(st.order) - st.short_units,
        "short_units": st.short_units,
        "pallets": round(_space(sim, st.order), 1),
        "kg": round(_kg(sim, st.order)),
        "eur": round(_eur(sim, st.order)),
        "status": _order_status(st, run),
        "rush": st.order.rush,
    }


def _truck_status(t: TruckState) -> str:
    if t.departed_at is not None:
        return f"left the hub {clock(t.departed_at)}"
    if t.door is not None:
        return f"at door {t.door}"
    if t.arrived_at is not None:
        return "waiting for a door"
    return "not arrived"


def _run(sim: TowerSim, appt_id: str) -> LinehaulRun | None:
    return next((r for r in sim.net.runs if r.appt.id == appt_id and not r.replaced), None)


def appointment_load(sim: TowerSim, appt_id: str) -> dict[str, Any]:
    """What one truck appointment brings to or takes from the hub."""
    now, hub = sim.env.now, sim.hub
    t = hub.trucks[appt_id]
    head: dict[str, Any] = {
        "id": appt_id,
        "direction": t.appt.direction.value,
        "site": t.appt.site_id,
        "carrier": t.appt.carrier,
        "status": _truck_status(t),
    }
    if t.appt.direction is Direction.INBOUND:
        delivery = hub.inbound.get(appt_id)
        by_product: dict[str, list[int]] = defaultdict(lambda: [0, 0])
        for hu in delivery.hus if delivery else ():
            by_product[hu.product_id][0] += 1
            by_product[hu.product_id][1] += hu.qty
        pr = _price(sim)
        rows: list[dict[str, Any]] = [
            {
                "product": pid,
                "name": hub.products[pid].name,
                "pallets": n,
                "units": u,
                "eur": round(u * pr[pid]),
            }
            for pid, (n, u) in sorted(by_product.items(), key=lambda kv: -kv[1][0])
        ]
        return head | {
            "pallets": sum(r["pallets"] for r in rows),
            "eur": sum(r["eur"] for r in rows),
            "products": rows,
        }
    run = _run(sim, appt_id)
    known = [st for st in t.orders if st.order.release_s <= now]
    rows = [_order_row(sim, st, run) for st in sorted(known, key=lambda s: s.order.release_s)]
    if run is not None and run.arrived_depot_s is not None:
        head["status"] = f"arrived in {t.appt.site_id} {clock(run.arrived_depot_s)}"
    capacity = static()[1].fleet.linehaul_capacity
    space = sum(_space(sim, st.order) for st in known)
    return head | {
        "vehicle": run.vehicle if run else None,
        "capacity_pallets": capacity,
        "planned_departure": clock(t.appt.planned_departure_s),
        "orders": rows,
        "orders_later": len(t.orders) - len(known),
        "totals": {
            "orders": len(rows),
            "lines": sum(r["lines"] for r in rows),
            "units": sum(r["units"] for r in rows),
            "pallets": math.ceil(space - 1e-9),
            "kg": sum(r["kg"] for r in rows),
            "eur": sum(r["eur"] for r in rows),
        },
    }


def _yesterday(sim: TowerSim) -> dict[str, list[OutboundOrder]]:
    data = sim.hub.data
    out: dict[str, list[OutboundOrder]] = defaultdict(list)
    for o in previous_day_orders(data.seed, data.day):
        out[o.customer_id].append(o)
    return out


def load(sim: TowerSim, vid: str) -> dict[str, Any]:
    """What a vehicle or a truck appointment carries. KeyError if the id is unknown."""
    hub, net = sim.hub, sim.net
    if vid in hub.trucks:
        return appointment_load(sim, vid)
    runs = [r for r in net.runs if r.vehicle == vid and not r.replaced]
    vehicle = net.vehicles.get(vid)
    if runs or (vehicle is not None and vehicle.kind == "linehaul"):
        return {
            "id": vid,
            "kind": "linehaul",
            "status": vehicle.status if vehicle else "planned",
            "runs": [appointment_load(sim, r.appt.id) for r in runs],
        }
    depot, seq = next(
        ((d, p.tours[vid]) for d, p in net.plans.items() if vid in p.tours), (None, None)
    )
    if depot is None or seq is None:
        raise KeyError(vid)
    network = static()[1]
    names = {c.id: c.name for c in hub.data.customers}
    by_stop = {s.id: s for s in net.deliveries}
    visits = {v.stop.id: v for v in net.visits}
    orders = _yesterday(sim)
    products = hub.products
    stops: list[dict[str, Any]] = []
    for sid in seq:
        s = by_stop[sid]
        v = visits.get(sid)
        stops.append(
            {
                "id": sid,
                "customer": names[s.customer_id],
                "town": network.nodes[s.node_id].name,
                "window": f"{clock(s.window_start_s)}-{clock(s.window_end_s)}",
                "pallets": s.pallets,
                "status": "delivered" if v else "on the truck",
                "arrived": clock(v.arrival_s) if v else None,
                "late_min": round(v.late_s / 60) if v else None,
                "orders": [
                    {
                        "id": o.id,
                        "lines": len(o.lines),
                        "units": _units(o),
                        "kg": round(
                            sum(ln.qty * products[ln.product_id].unit_weight_kg for ln in o.lines)
                        ),
                        "eur": round(_eur(sim, o)),
                    }
                    for o in orders.get(s.customer_id, [])
                ],
            }
        )
    return {
        "id": vid,
        "kind": "delivery",
        "depot": depot,
        "status": vehicle.status if vehicle else "tour starts 07:00",
        "stops": stops,
        "totals": {
            "stops": len(stops),
            "delivered": sum(1 for s in stops if s["status"] == "delivered"),
            "orders": sum(len(s["orders"]) for s in stops),
            "pallets": sum(s["pallets"] for s in stops),
            "eur": sum(o["eur"] for s in stops for o in s["orders"]),
        },
    }


# ------------------------------------------------------------------ sites
def _daily_demand(hub: HubSim, pid: str) -> float:
    p = hub.products[pid]
    return p.lines_per_day * mean_qty(p.units_per_hu, CFG)


def hub_site(sim: TowerSim) -> dict[str, Any]:
    """Stock in the hub racks, cover in days of demand, and what to refill."""
    hub = sim.hub
    pr = _price(sim)
    units: dict[str, int] = defaultdict(int)
    pallets: dict[str, int] = defaultdict(int)
    for hu in hub.bin_hu.values():
        if hu is not None and hu.qty > 0:
            units[hu.product_id] += hu.qty
            pallets[hu.product_id] += 1
    rows = []
    for p in hub.data.products:
        demand = _daily_demand(hub, p.id)
        cover = units[p.id] / demand if demand > 0 else None
        rows.append((p, demand, cover))
    refill: list[dict[str, Any]] = []
    for p, demand, cover in sorted(
        (r for r in rows if r[2] is not None and r[2] < REORDER_COVER_DAYS),
        key=lambda r: (r[0].abc.value, r[2]),
    ):
        missing = max(0.0, TARGET_COVER_DAYS * demand - units[p.id])
        order_pallets = math.ceil(missing / p.units_per_hu)
        refill.append(
            {
                "product": p.id,
                "name": p.name,
                "abc": p.abc.value,
                "units": units[p.id],
                "daily_demand": round(demand, 1),
                "cover_days": math.floor((cover or 0.0) * 100) / 100,  # never shown as 1.0
                "order_pallets": order_pallets,
                "unit_eur": pr[p.id],
                "order_eur": round(order_pallets * p.units_per_hu * pr[p.id]),
            }
        )
    abc: list[dict[str, Any]] = []
    for cls in ("A", "B", "C"):
        group = [r for r in rows if r[0].abc.value == cls]
        abc.append(
            {
                "abc": cls,
                "products": len(group),
                "pallets": sum(pallets[p.id] for p, _, _ in group),
                "units": sum(units[p.id] for p, _, _ in group),
                "eur": round(sum(units[p.id] * pr[p.id] for p, _, _ in group)),
                "below_cover": sum(1 for r in refill if r["abc"] == cls),
            }
        )
    stored = sum(pallets.values())
    fill = 100.0 * stored / len(hub.bins)
    kg = sum(units[p.id] * p.unit_weight_kg for p in hub.data.products)
    a_low = next(g["below_cover"] for g in abc if g["abc"] == "A")
    gauges = [
        _gauge("Rack bins in use", fill, "%", BIN_FILL_WATCH, BIN_FILL_ACT),
        _gauge("A products under one day of stock", a_low, "products", 1, 5),
        _gauge("Units short at picking today", hub.counters["short_units"], "units", 1, 50),
    ]
    inbound = [t for t in hub.trucks.values() if t.appt.direction is Direction.INBOUND]
    outbound = [t for t in hub.trucks.values() if t.appt.direction is Direction.OUTBOUND]
    return {
        "stock": {
            "pallets": stored,
            "bins": len(hub.bins),
            "bin_fill_pct": round(fill, 1),
            "units": sum(units.values()),
            "kg": round(kg),
            "eur": sum(g["eur"] for g in abc),
            "refill_eur": sum(r["order_eur"] for r in refill),
            "products_in_stock": sum(1 for v in units.values() if v > 0),
        },
        "today": {
            "pallets_put_away": int(hub.counters["putaways"]),
            "inbound_trucks_done": sum(1 for t in inbound if t.departed_at is not None),
            "inbound_trucks": len(inbound),
            "orders_shipped": sum(len(t.orders) for t in outbound if t.departed_at is not None),
            "lines_picked": hub.picked_lines,
            "short_units": int(hub.counters["short_units"]),
        },
        "abc": abc,
        "refill": refill,
        "gauges": gauges,
        "state": _worst(g["state"] for g in gauges),
    }


def depot_site(sim: TowerSim, depot: str) -> dict[str, Any]:
    """Pallets at a depot: today's stops still to deliver plus what came from the hub
    for tomorrow, against tomorrow's delivery fleet."""
    hub, net = sim.hub, sim.net
    network = static()[1]
    fleet = network.fleet
    runs = [r for r in net.runs if r.appt.site_id == depot and not r.replaced]
    arrived = [r for r in runs if r.arrived_depot_s is not None]
    received = [st for r in arrived for st in hub.trucks[r.appt.id].orders]
    names = {c.id: c.name for c in hub.data.customers}
    towns = customer_nodes(hub.data.customers, network)
    lines_by_customer: dict[str, list[OutboundOrderLine]] = defaultdict(list)
    orders_by_customer: dict[str, int] = defaultdict(int)
    eur_by_customer: dict[str, float] = defaultdict(float)
    for st in received:
        lines_by_customer[st.order.customer_id].extend(st.order.lines)
        orders_by_customer[st.order.customer_id] += 1
        eur_by_customer[st.order.customer_id] += _eur(sim, st.order)
    tomorrow: list[dict[str, Any]] = [
        {
            "customer": names[cid],
            "town": network.nodes[towns[cid]].name,
            "orders": orders_by_customer[cid],
            "pallets": customer_pallets(n, hub.products),
            "eur": round(eur_by_customer[cid]),
        }
        for cid, n in sorted(lines_by_customer.items())
    ]
    stops = [s for s in net.deliveries if s.depot == depot]
    visits = {v.stop.id: v for v in net.visits if v.stop.depot == depot}
    left_today = [s for s in stops if s.id not in visits]
    products = hub.products
    pr = _price(sim)
    units: dict[str, int] = defaultdict(int)
    for st in received:
        for line in st.order.lines:
            units[line.product_id] += line.qty
    top = [
        {
            "product": pid,
            "name": products[pid].name,
            "abc": products[pid].abc.value,
            "units": u,
            "kg": round(u * products[pid].unit_weight_kg),
            "eur": round(u * pr[pid]),
        }
        for pid, u in sorted(units.items(), key=lambda kv: (-kv[1], kv[0]))[:8]
    ]
    yesterday = _yesterday(sim)
    left_eur = sum(_eur(sim, o) for s in left_today for o in yesterday.get(s.customer_id, []))
    pallets_tomorrow = sum(c["pallets"] for c in tomorrow)
    capacity = fleet.delivery_per_depot * fleet.delivery_capacity
    load_pct = 100.0 * pallets_tomorrow / capacity
    late_stops = sum(1 for v in visits.values() if v.late_s > 0)
    on_road = [r for r in runs if r.departed_hub_s is not None and r.arrived_depot_s is None]
    gauges = [
        _gauge("Tomorrow's load on delivery trucks", load_pct, "%", TOMORROW_WATCH, TOMORROW_ACT),
        _gauge("Customer stops late today", late_stops, "stops", 1, 3),
    ]
    return {
        "stock": {
            "pallets": pallets_tomorrow + sum(s.pallets for s in left_today),
            "pallets_for_tomorrow": pallets_tomorrow,
            "pallets_left_today": sum(s.pallets for s in left_today),
            "orders": len(received),
            "units": sum(units.values()),
            "kg": round(sum(u * products[p].unit_weight_kg for p, u in units.items())),
            "eur_from_hub": round(sum(u * pr[p] for p, u in units.items())),
            "eur_left_today": round(left_eur),
            "eur": round(sum(u * pr[p] for p, u in units.items()) + left_eur),
        },
        "today": {
            "stops_planned": len(stops),
            "stops_delivered": len(visits),
            "stops_late": late_stops,
            "pallets_delivered": sum(v.stop.pallets for v in visits.values()),
            "linehauls_arrived": len(arrived),
            "linehauls": len(runs),
        },
        "fleet": {
            "delivery_trucks": fleet.delivery_per_depot,
            "pallets_per_truck": fleet.delivery_capacity,
            "capacity_pallets": capacity,
            "extra_trucks_needed": max(
                0, math.ceil((pallets_tomorrow - capacity) / fleet.delivery_capacity)
            ),
        },
        "linehauls": [
            {
                "id": r.appt.id,
                "vehicle": r.vehicle,
                "orders": len(hub.trucks[r.appt.id].orders),
                "status": (
                    f"arrived {clock(r.arrived_depot_s)}"
                    if r.arrived_depot_s is not None
                    else "on the road"
                    if r in on_road
                    else "at or due at the hub"
                ),
            }
            for r in runs
        ],
        "customers_tomorrow": tomorrow,
        "top_products": top,
        "gauges": gauges,
        "state": _worst(g["state"] for g in gauges),
    }


def site(sim: TowerSim, site_id: str) -> dict[str, Any]:
    network = static()[1]
    if site_id == network.hub:
        return {"kind": "hub", "as_of": clock(sim.env.now)} | hub_site(sim)
    if site_id in network.depots:
        return {"kind": "depot", "as_of": clock(sim.env.now)} | depot_site(sim, site_id)
    raise KeyError(site_id)


def site_ids() -> list[tuple[str, str]]:
    network = static()[1]
    ids = [network.hub, *network.depots]
    return [(i, network.nodes[i].name) for i in ids]
