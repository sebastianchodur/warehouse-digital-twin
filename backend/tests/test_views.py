from collections import Counter

from fastapi.testclient import TestClient

from twin import views
from twin.api import create_app
from twin.domain import Direction
from twin.scenarios import ScenarioSpec, build, static

SPEC = ScenarioSpec(seed=15)


def test_every_order_is_on_exactly_one_outbound_truck() -> None:
    sim = views.end_of_day(SPEC)
    outbound = [a.id for a in sim.hub.data.appointments if a.direction is Direction.OUTBOUND]
    seen = Counter(row["id"] for aid in outbound for row in views.load(sim, aid)["orders"])
    assert set(seen) == {o.id for o in sim.hub.data.orders}
    assert max(seen.values()) == 1


def test_linehaul_vehicle_lists_its_runs_and_order_totals_add_up() -> None:
    sim = views.end_of_day(SPEC)
    v = views.load(sim, "LH-BB-1")
    assert v["kind"] == "linehaul" and [r["id"] for r in v["runs"]] == ["OUT-1-BB-1", "OUT-1-BB-2"]
    for run in v["runs"]:
        assert run["totals"]["orders"] == len(run["orders"])
        assert run["totals"]["lines"] == sum(o["lines"] for o in run["orders"])
        assert all(o["status"] == "at depot" for o in run["orders"])


def test_delivery_tour_lists_yesterdays_orders_per_stop() -> None:
    sim = views.end_of_day(SPEC)
    stops = set()
    for depot, plan in sim.net.plans.items():
        for vid, seq in plan.tours.items():
            if not seq:
                continue
            tour = views.load(sim, vid)
            assert tour["kind"] == "delivery" and tour["depot"] == depot
            for s in tour["stops"]:
                assert s["orders"], f"stop {s['id']} has no orders"
                stops.add(s["id"])
    assert stops == {s.id for s in sim.net.deliveries}


def test_inbound_truck_lists_pallets_by_product() -> None:
    sim = views.end_of_day(SPEC)
    load = views.load(sim, "IN-1-01")
    delivery = sim.hub.inbound["IN-1-01"]
    assert load["pallets"] == len(delivery.hus)


def test_hub_stock_balances_over_the_day() -> None:
    sim = views.end_of_day(SPEC)
    hub = sim.hub
    assert hub.counters["putaway_no_space"] == 0
    start = sum(hu.qty for hu in hub.data.initial_hus)
    received = sum(hu.qty for d in hub.data.inbound for hu in d.hus)
    picked = sum(
        sum(line.qty for line in st.order.lines) - st.short_units
        for st in hub.orders.values()
        if st.released_at is not None
    )
    assert views.site(sim, "ZA")["stock"]["units"] == start + received - picked


def test_refill_list_holds_only_products_under_one_day() -> None:
    site = views.site(views.end_of_day(SPEC), "ZA")
    assert site["refill"]
    for r in site["refill"]:
        assert r["cover_days"] < views.REORDER_COVER_DAYS
        assert r["order_pallets"] >= 1
    assert sum(g["below_cover"] for g in site["abc"]) == len(site["refill"])


def test_depot_end_of_day_holds_everything_the_hub_sent() -> None:
    sim = views.end_of_day(SPEC)
    for depot in ("BA", "KE", "BB", "BRNO", "OSTRAVA"):
        site = views.site(sim, depot)
        sent = sum(
            len(t.orders)
            for t in sim.hub.trucks.values()
            if t.appt.direction is Direction.OUTBOUND and t.appt.site_id == depot
        )
        assert site["stock"]["orders"] == sent
        assert site["stock"]["pallets_for_tomorrow"] == sum(
            c["pallets"] for c in site["customers_tomorrow"]
        )
        assert site["today"]["stops_delivered"] == site["today"]["stops_planned"]


def test_live_view_hides_orders_not_received_yet() -> None:
    sim = build(SPEC)
    sim.run_until(0.0)
    load = views.load(sim, "OUT-1-BB-2")
    assert load["orders"] == [] and load["orders_later"] > 0


def test_site_and_load_endpoints() -> None:
    c = TestClient(create_app(15, run_clock=False))
    tiles = c.get("/api/sites").json()
    assert [t["id"] for t in tiles] == ["ZA", "BA", "KE", "BB", "BRNO", "OSTRAVA"]
    bb = c.get("/api/sites/BB").json()
    assert bb["now"]["as_of"] == "06:00" and bb["end"]["kind"] == "depot"
    assert c.get("/api/sites/PRAHA").status_code == 404
    assert c.get("/api/loads/LH-BB-1").json()["kind"] == "linehaul"
    assert c.get("/api/loads/NOPE").status_code == 404


def test_prices_are_seeded_and_do_not_change_other_data() -> None:
    from twin.datagen import make_prices, make_products

    products = make_products(15, views.CFG)
    assert make_prices(15, products) == make_prices(15, products)
    assert make_prices(15, products) != make_prices(16, products)
    assert all(0.4 <= v <= 900 for v in make_prices(15, products).values())


def test_euro_values_match_units_times_price() -> None:
    sim = views.end_of_day(SPEC)
    pr = views.prices(15)
    hub = views.site(sim, "ZA")
    held = [hu for hu in sim.hub.bin_hu.values() if hu is not None and hu.qty > 0]
    stock_eur = sum(hu.qty * pr[hu.product_id] for hu in held)
    assert abs(hub["stock"]["eur"] - stock_eur) <= 3  # rounded per ABC class
    for r in hub["refill"]:
        units = r["order_pallets"] * sim.hub.products[r["product"]].units_per_hu
        assert r["order_eur"] == round(units * r["unit_eur"])
    run = views.load(sim, "OUT-1-BB-1")
    assert run["totals"]["eur"] == sum(o["eur"] for o in run["orders"]) > 0
    bb = views.site(sim, "BB")
    customers = bb["customers_tomorrow"]
    assert abs(bb["stock"]["eur_from_hub"] - sum(c["eur"] for c in customers)) <= len(customers)
    start = build(SPEC)
    start.run_until(0.0)
    ke = views.site(start, "KE")["stock"]
    assert ke["eur_from_hub"] == 0 and ke["eur"] == ke["eur_left_today"] > 0


def test_generator_capacity_matches_network_config():
    from twin.datagen import DemandConfig

    assert DemandConfig().linehaul_pallets == static()[1].fleet.linehaul_capacity


def test_no_linehaul_is_loaded_over_capacity():
    from twin.datagen import make_dataset
    from twin.load import pallets

    layout, network = static()
    for seed in range(1, 11):
        d = make_dataset(seed, layout)
        products = {p.id: p for p in d.products}
        space: dict[str, float] = {}
        for o in d.orders:
            space[o.appointment_id] = space.get(o.appointment_id, 0.0) + pallets(o.lines, products)
        assert max(space.values()) <= network.fleet.linehaul_capacity


def test_truck_room_turns_orders_away_when_full():
    from twin.datagen import _assign_truck
    from twin.domain import TruckAppointment

    trucks = [
        TruckAppointment(
            id=f"T{i}",
            carrier="c",
            direction=Direction.OUTBOUND,
            site_id="BB",
            planned_arrival_s=t - 3600,
            arrival_s=t - 3600,
            planned_departure_s=t,
        )
        for i, t in enumerate((40_000.0, 60_000.0))
    ]
    room = {"T0": 0.5, "T1": 33.0}
    first = _assign_truck(0.0, "BB", trucks, 0.0, room, 1.0)
    assert first is not None and first.id == "T1"  # the earlier truck is full
    room["T1"] = 0.2
    assert _assign_truck(0.0, "BB", trucks, 0.0, room, 1.0) is None  # ships tomorrow
