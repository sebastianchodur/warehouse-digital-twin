import itertools

import pytest

from twin.datagen import DemandConfig, make_dataset
from twin.datagen.deliveries import make_deliveries
from twin.layout import Layout
from twin.network import Network, point_along
from twin.opt.tours import Truck, booking_order, evaluate, nearest_neighbour, plan_tours
from twin.sim.tower import run_day


def test_road_matrix_is_plausible(network: Network) -> None:
    hub = network.hub
    for depot in network.depots:
        km = network.distance(hub, depot) / 1000
        hours = network.duration(hub, depot) / 3600
        assert 50 < km < 400
        assert 40 < km / hours < 110  # average truck speed in km/h
    assert network.has_road_shape(hub, "BA") and network.has_road_shape("BA", hub)


def test_point_along_a_shape(network: Network) -> None:
    shape = network.shape(network.hub, "BA")
    assert point_along(shape, 0) == tuple(shape[0])
    assert point_along(shape, 1) == tuple(shape[-1])
    lat, lon = point_along(shape, 0.5)
    assert 48.0 < lat < 49.3 and 17.0 < lon < 18.8


def test_every_customer_has_a_town_and_a_delivery(network: Network) -> None:
    stops = make_deliveries(1, 2, network)
    assert len({s.customer_id for s in stops}) == len(stops) == 60
    for s in stops:
        assert network.nodes[s.node_id].depot == s.depot
        assert s.window_start_s < s.window_end_s


def _depot(network: Network, depot: str, seed: int):  # type: ignore[no-untyped-def]
    f = network.fleet
    stops = [s for s in make_deliveries(seed, 6, network) if s.depot == depot]
    trucks = [
        Truck(f"T{i}", depot, f.delivery_capacity, f.delivery_start_s, f.delivery_end_s)
        for i in range(4)
    ]
    kw = {"duration": network.duration, "distance": network.distance}
    service = (f.service_s_per_stop, f.service_s_per_pallet)
    return stops, trucks, kw, service


@pytest.mark.parametrize("depot", ["BA", "KE", "BB", "BRNO", "OSTRAVA"])
def test_tours_are_feasible(network: Network, depot: str) -> None:
    stops, trucks, kw, (ps, pp) = _depot(network, depot, 3)
    plan = plan_tours(stops, trucks, **kw, per_stop=ps, per_pallet=pp)
    visited = [sid for seq in plan.tours.values() for sid in seq]
    assert sorted(visited) == sorted(s.id for s in stops) and not plan.unassigned
    pallets = {s.id: s.pallets for s in stops}
    for seq in plan.tours.values():
        assert sum(pallets[s] for s in seq) <= trucks[0].capacity
    assert plan == plan_tours(stops, trucks, **kw, per_stop=ps, per_pallet=pp)


def test_solver_beats_both_baselines_on_distance(network: Network) -> None:
    totals = {"booking": 0.0, "nearest": 0.0, "solver": 0.0}
    late = {"booking": 0, "solver": 0}
    for depot in network.depots:
        stops, trucks, kw, (ps, pp) = _depot(network, depot, 2)
        for name, plan in (
            ("booking", booking_order(stops, trucks)),
            ("nearest", nearest_neighbour(stops, trucks, distance=network.distance)),
            ("solver", plan_tours(stops, trucks, **kw, per_stop=ps, per_pallet=pp)),
        ):
            k = evaluate(plan, stops, trucks, network.duration, network.distance, ps, pp)
            totals[name] += k.km
            if name in late:
                late[name] += k.late_stops
    assert totals["solver"] < totals["nearest"] < totals["booking"]
    assert late["solver"] <= late["booking"]


def test_tower_day_links_hub_and_network(layout: Layout, network: Network) -> None:
    data = make_dataset(1, layout, cfg=DemandConfig(disruptions=False))
    r = run_day(layout, network, data, make_deliveries(1, 1, network))
    assert r.hub.violations == []
    assert all(run.arrived_depot_s is not None for run in r.network.runs)
    assert len(r.network.visits) == 60
    chained = [run for run in r.network.runs if run.vehicle.endswith("-1")]
    trucks = {t.appt.id: t for t in r.hub.trucks}
    for a, b in itertools.pairwise(chained):
        if a.vehicle == b.vehicle:
            # the second run starts only after the same truck came back from the depot
            arrived = trucks[b.appt.id].arrived_at
            assert (
                arrived is not None
                and a.arrived_depot_s is not None
                and arrived > a.arrived_depot_s
            )


def test_road_delay_on_a_corridor_reaches_the_hub(layout: Layout, network: Network) -> None:
    data = make_dataset(1, layout, cfg=DemandConfig(disruptions=False))
    deliveries = make_deliveries(1, 1, network)
    base = run_day(layout, network, data, deliveries)
    network.corridor_factor[frozenset((network.hub, "BA"))] = 1.6
    try:
        slow = run_day(layout, network, data, deliveries)
    finally:
        network.corridor_factor.clear()
    second = "OUT-1-BA-2"
    arrival = {
        r: {t.appt.id: t.arrived_at for t in x.hub.trucks}
        for r, x in (("base", base), ("slow", slow))
    }
    assert arrival["slow"][second] > arrival["base"][second] + 1800  # type: ignore[operator]
    assert slow.network.final["linehauls_late"] >= 1  # type: ignore[operator]
