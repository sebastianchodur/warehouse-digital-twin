"""Seeded synthetic data for one hub day.

Everything exogenous is generated up front: products, customers, initial stock,
truck appointments, inbound deliveries, outbound orders and disruptions. The
same (seed, day) always gives the same dataset, and each part uses its own
random stream, so changing one part does not change the others.

Demand follows a heavy-tailed (Pareto-like) velocity curve, which yields the
usual ABC split. Products belong to families and orders mostly stay inside one
family, which gives the co-ordering (affinity) structure that slotting can use.
"""

import math
from dataclasses import dataclass, field

import numpy as np

from twin.domain import (
    AbcClass,
    Customer,
    Dataset,
    Direction,
    Disruption,
    DisruptionKind,
    HandlingUnit,
    InboundDelivery,
    OutboundOrder,
    OutboundOrderLine,
    Product,
    TruckAppointment,
)
from twin.layout import Layout
from twin.load import pallets
from twin.rng import stream

HOUR = 3600.0
CUTOFF_LEAD_S = 2.5 * HOUR  # an order must be released this long before its truck departs

OUTBOUND_SITES = ("BA", "KE", "BB", "BRNO", "OSTRAVA")
INBOUND_SITES = ("TRNAVA", "NITRA", "POVAZSKA_BYSTRICA", "KYSUCKE_NOVE_MESTO", "MARTIN")
CARRIERS = ("Tatra Trans", "Vah Logistik", "Karpaty Cargo", "Morava Freight", "Fatra Line")
NAME_A = ("Kovo", "Stroj", "Elektro", "Plast", "Auto", "Tech", "Hydro", "Metal", "Agro", "Termo")
NAME_B = ("servis", "mont", "dielne", "system", "parts", "prom", "tech", "flex", "line", "work")


@dataclass(frozen=True)
class DemandConfig:
    products: int = 400
    families: int = 40
    customers: int = 60
    orders_per_day: int = 600
    line_geometric_p: float = 0.3
    max_lines: int = 12
    in_family_share: float = 0.65
    qty_share_of_hu: float = 0.08
    stock_cover_days: float = 3.5
    max_bin_fill: float = 0.75
    inbound_trucks: int = 8
    linehaul_pallets: float = 33.0  # must match fleet.linehaul.capacity_pallets in network.yaml
    # Relative order intake per hour from 06:00 to 20:00. Orders after a site's last
    # cut-off ship tomorrow and are not part of this day.
    hourly_profile: tuple[float, ...] = field(default=(3, 5, 8, 10, 10, 7, 6, 8, 9, 8, 6, 4, 3, 2))
    disruptions: bool = True


def mean_qty(units_per_hu: int, cfg: DemandConfig) -> float:
    return max(1.0, round(units_per_hu * cfg.qty_share_of_hu))


def make_products(seed: int, cfg: DemandConfig) -> tuple[Product, ...]:
    rng = stream(seed, "products")
    raw = np.sort(rng.lognormal(0.0, 1.9, cfg.products))[::-1]
    share = raw / raw.sum()
    expected_lines = cfg.orders_per_day / cfg.line_geometric_p
    cum = np.cumsum(share)
    families = rng.integers(0, cfg.families, cfg.products)
    weights = np.clip(rng.lognormal(0.0, 0.8, cfg.products), 0.1, 40.0)
    out = []
    for i in range(cfg.products):
        abc = AbcClass.A if cum[i] <= 0.80 else AbcClass.B if cum[i] <= 0.95 else AbcClass.C
        w = float(round(weights[i], 2))
        units = int(rng.choice([12, 24, 36, 48, 60, 96, 120]))
        units = max(1, min(units, int(1400 // w)))
        out.append(
            Product(
                id=f"P{i + 1:04d}",
                name=f"Part {i + 1:04d}",
                family=int(families[i]),
                abc=abc,
                unit_weight_kg=w,
                units_per_hu=units,
                length_m=float(round(rng.uniform(0.1, 0.6), 2)),
                width_m=float(round(rng.uniform(0.1, 0.4), 2)),
                height_m=float(round(rng.uniform(0.05, 0.4), 2)),
                lines_per_day=float(round(share[i] * expected_lines, 4)),
            )
        )
    return tuple(out)


def make_prices(seed: int, products: tuple[Product, ...]) -> dict[str, float]:
    """List price per unit in EUR, from its own random stream so other data does not change.

    Prices are log-normal around 18 EUR and rise mildly with unit weight, like
    industrial spare parts: most are cheap, a few cost a few hundred euros.
    """
    rng = stream(seed, "prices")
    out = {}
    for p in products:
        base = float(rng.lognormal(math.log(18.0), 0.9)) * p.unit_weight_kg**0.3
        out[p.id] = round(min(900.0, max(0.4, base)), 2)
    return out


def make_customers(seed: int, cfg: DemandConfig) -> tuple[Customer, ...]:
    rng = stream(seed, "customers")
    out = []
    for i in range(cfg.customers):
        name = f"{rng.choice(NAME_A)}{rng.choice(NAME_B)} {i + 1:02d} s. r. o."
        out.append(Customer(id=f"C{i + 1:03d}", name=name, site_id=OUTBOUND_SITES[i % 5]))
    return tuple(out)


def expected_hus_per_day(p: Product, cfg: DemandConfig) -> float:
    return p.lines_per_day * mean_qty(p.units_per_hu, cfg) / p.units_per_hu


def make_initial_stock(
    seed: int, layout: Layout, products: tuple[Product, ...], cfg: DemandConfig
) -> tuple[HandlingUnit, ...]:
    """Stock after weeks of operation: products spread over random bins (slotting as received)."""
    rng = stream(seed, "initial-stock")
    counts = {
        p.id: max(1, math.ceil(expected_hus_per_day(p, cfg) * cfg.stock_cover_days))
        for p in products
    }
    limit = int(len(layout.bins) * cfg.max_bin_fill)
    total = sum(counts.values())
    if total > limit:
        scale = limit / total
        counts = {k: max(1, int(v * scale)) for k, v in counts.items()}
    by_id = {p.id: p for p in products}
    hus = [(pid, k) for pid, n in counts.items() for k in range(n)]
    # Heaviest first, so heavy pallets still find a bin on a level that can carry them.
    hus.sort(key=lambda h: -by_id[h[0]].hu_weight_kg)
    order = rng.permutation(len(layout.bins))
    free = [layout.bins[i] for i in order]
    used: set[str] = set()
    out = []
    for n, (pid, _) in enumerate(hus):
        p = by_id[pid]
        b = next(b for b in free if b.id not in used and b.max_weight_kg >= p.hu_weight_kg)
        used.add(b.id)
        partial = rng.random() < 0.3
        qty = int(rng.integers(1, p.units_per_hu + 1)) if partial else p.units_per_hu
        out.append(HandlingUnit(id=f"HU-I-{n + 1:05d}", product_id=pid, qty=qty, bin_id=b.id))
    return tuple(out)


def make_outbound_appointments(seed: int, day: int) -> list[TruckAppointment]:
    rng = stream(seed, f"outbound-{day}")
    out = []
    for i, site in enumerate(OUTBOUND_SITES):
        for k, base in enumerate((6 * HOUR, 13.5 * HOUR)):
            dep = base + i * 1800
            planned_arr = dep - HOUR
            arr = planned_arr + float(np.clip(rng.normal(0, 600), -1800, 1800))
            out.append(
                TruckAppointment(
                    id=f"OUT-{day}-{site}-{k + 1}",
                    carrier=str(rng.choice(CARRIERS)),
                    direction=Direction.OUTBOUND,
                    site_id=site,
                    planned_arrival_s=planned_arr,
                    arrival_s=round(arr, 1),
                    planned_departure_s=dep,
                )
            )
    return out


def make_inbound(
    seed: int, day: int, products: tuple[Product, ...], cfg: DemandConfig
) -> tuple[list[TruckAppointment], list[InboundDelivery]]:
    rng = stream(seed, f"inbound-{day}")
    appts = []
    for k in range(cfg.inbound_trucks):
        planned = 0.5 * HOUR + k * 80 * 60
        arr = planned + float(np.clip(rng.normal(300, 1200), -1200, 3600))
        appts.append(
            TruckAppointment(
                id=f"IN-{day}-{k + 1:02d}",
                carrier=str(rng.choice(CARRIERS)),
                direction=Direction.INBOUND,
                site_id=INBOUND_SITES[k % len(INBOUND_SITES)],
                planned_arrival_s=planned,
                arrival_s=round(arr, 1),
            )
        )
    loads: list[list[HandlingUnit]] = [[] for _ in appts]
    for p in products:
        n = int(rng.poisson(expected_hus_per_day(p, cfg)))
        for _ in range(n):
            t = int(rng.integers(0, len(appts)))
            hu_id = f"HU-{day}-{t + 1:02d}-{len(loads[t]) + 1:03d}"
            loads[t].append(HandlingUnit(id=hu_id, product_id=p.id, qty=p.units_per_hu))
    deliveries = [
        InboundDelivery(id=f"ID-{a.id}", appointment_id=a.id, hus=tuple(h))
        for a, h in zip(appts, loads, strict=True)
    ]
    return appts, deliveries


def _assign_truck(
    release: float,
    site: str,
    outbound: list[TruckAppointment],
    lead_s: float,
    room: dict[str, float] | None = None,
    need: float = 0.0,
) -> TruckAppointment | None:
    """First truck to the site whose cut-off (departure minus lead time) is after the release
    and that still has `need` pallet places free in `room`.

    None means the order missed today's last cut-off, or every truck is full, and it ships
    tomorrow.
    """
    options = sorted(
        (a for a in outbound if a.site_id == site), key=lambda a: a.planned_departure_s or 0
    )
    for a in options:
        if a.planned_departure_s is None or a.planned_departure_s - lead_s < release:
            continue
        if room is not None and room[a.id] < need:
            continue
        return a
    return None


def make_orders(
    seed: int,
    day: int,
    products: tuple[Product, ...],
    customers: tuple[Customer, ...],
    outbound: list[TruckAppointment],
    cfg: DemandConfig,
) -> list[OutboundOrder]:
    rng = stream(seed, f"orders-{day}")
    vel = np.array([p.lines_per_day for p in products])
    fam = np.array([p.family for p in products])
    fam_pop = np.array([vel[fam == f].sum() for f in range(cfg.families)])
    prof = np.array(cfg.hourly_profile, dtype=float)
    n_orders = int(rng.poisson(cfg.orders_per_day))
    hours = rng.choice(len(prof), size=n_orders, p=prof / prof.sum())
    releases = np.sort(hours * HOUR + rng.uniform(0, HOUR, n_orders))
    by_id = {p.id: p for p in products}
    room = {a.id: cfg.linehaul_pallets for a in outbound}
    out = []
    for n, release in enumerate(releases):
        cust = customers[int(rng.integers(0, len(customers)))]
        f = int(rng.choice(cfg.families, p=fam_pop / fam_pop.sum()))
        in_fam = np.flatnonzero(fam == f)
        n_lines = min(cfg.max_lines, int(rng.geometric(cfg.line_geometric_p)))
        chosen: list[int] = []
        for _ in range(n_lines * 4):
            if len(chosen) == n_lines:
                break
            pool = (
                in_fam
                if (rng.random() < cfg.in_family_share and len(in_fam))
                else np.arange(len(products))
            )
            w = vel[pool] / vel[pool].sum()
            i = int(rng.choice(pool, p=w))
            if i not in chosen:
                chosen.append(i)
        oid = f"O{day}-{n + 1:04d}"
        lines = []
        for k, i in enumerate(chosen):
            p = products[i]
            qty = 1 + int(rng.poisson(mean_qty(p.units_per_hu, cfg) - 1))
            lines.append(
                OutboundOrderLine(
                    id=f"{oid}-{k + 1}", product_id=p.id, qty=min(qty, p.units_per_hu)
                )
            )
        need = pallets(lines, by_id)
        truck = _assign_truck(
            float(release), cust.site_id, outbound, CUTOFF_LEAD_S, room=room, need=need
        )
        if truck is None:
            continue
        room[truck.id] -= need
        out.append(
            OutboundOrder(
                id=oid,
                customer_id=cust.id,
                appointment_id=truck.id,
                release_s=round(float(release), 1),
                lines=tuple(lines),
            )
        )
    return out


def make_dataset(
    seed: int, layout: Layout, day: int = 1, cfg: DemandConfig | None = None
) -> Dataset:
    cfg = cfg or DemandConfig()
    products = make_products(seed, cfg)
    customers = make_customers(seed, cfg)
    stock = make_initial_stock(seed, layout, products, cfg)
    outbound = make_outbound_appointments(seed, day)
    inbound_appts, deliveries = make_inbound(seed, day, products, cfg)
    orders = make_orders(seed, day, products, customers, outbound, cfg)
    appts = outbound + inbound_appts
    disruptions: list[Disruption] = []
    if cfg.disruptions:
        appts, orders, disruptions = _disrupt(seed, day, appts, orders, outbound)
    return Dataset(
        seed=seed,
        day=day,
        products=products,
        customers=customers,
        initial_hus=stock,
        appointments=tuple(sorted(appts, key=lambda a: a.arrival_s)),
        inbound=tuple(deliveries),
        orders=tuple(orders),
        disruptions=tuple(disruptions),
    )


def _disrupt(
    seed: int,
    day: int,
    appts: list[TruckAppointment],
    orders: list[OutboundOrder],
    outbound: list[TruckAppointment],
) -> tuple[list[TruckAppointment], list[OutboundOrder], list[Disruption]]:
    rng = stream(seed, f"disruptions-{day}")
    events: list[Disruption] = []
    appts = list(appts)
    if rng.random() < 0.5:
        i = int(rng.integers(0, len(appts)))
        a = appts[i]
        delay = float(rng.uniform(1, 3) * HOUR)
        appts[i] = a.model_copy(update={"arrival_s": round(a.arrival_s + delay, 1)})
        events.append(
            Disruption(
                id=f"X{day}-1",
                kind=DisruptionKind.LATE_TRUCK,
                at_s=max(0.0, a.planned_arrival_s - 1800),
                target_id=a.id,
                duration_s=round(delay, 1),
                note=f"{a.carrier} from {a.site_id}"
                if a.direction is Direction.INBOUND
                else f"{a.carrier} to {a.site_id}",
            )
        )
    if rng.random() < 0.4:
        at = float(rng.uniform(2, 10) * HOUR)
        events.append(
            Disruption(
                id=f"X{day}-2",
                kind=DisruptionKind.FORKLIFT_BREAKDOWN,
                at_s=round(at, 1),
                target_id="forklift",
                duration_s=round(float(rng.uniform(0.5, 1.5) * HOUR), 1),
            )
        )
    if rng.random() < 0.5 and orders:
        i = int(rng.integers(0, len(orders)))
        o = orders[i]
        release = float(rng.uniform(3, 9) * HOUR)
        site = next(a.site_id for a in outbound if a.id == o.appointment_id)
        truck = _assign_truck(release, site, outbound, lead_s=1.5 * HOUR)
        if truck is None:
            return appts, orders, events
        orders = list(orders)
        orders[i] = o.model_copy(
            update={"release_s": round(release, 1), "rush": True, "appointment_id": truck.id}
        )
        orders.sort(key=lambda x: x.release_s)
        events.append(
            Disruption(
                id=f"X{day}-3",
                kind=DisruptionKind.RUSH_ORDER,
                at_s=round(release, 1),
                target_id=o.id,
            )
        )
    return appts, orders, events
