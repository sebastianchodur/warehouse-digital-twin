import random

import pytest

from twin.layout import Layout
from twin.opt.routing import (
    BatchLimits,
    PickRequest,
    batch_orders,
    route_length,
    s_shape,
    single_orders,
    tsp,
)


def _sample(layout: Layout, n: int, seed: int):  # type: ignore[no-untyped-def]
    return random.Random(seed).sample(list(layout.bins), n)


@pytest.mark.parametrize("n", [1, 2, 3, 8, 20, 40])
def test_tsp_visits_every_stop_once_and_never_loses_to_s_shape(layout: Layout, n: int) -> None:
    for seed in range(5):
        stops = _sample(layout, n, seed)
        route = tsp(layout, stops)
        assert sorted(b.id for b in route) == sorted(b.id for b in stops)
        depot = layout.pack_station
        assert (
            route_length(layout, depot, route, depot)
            <= route_length(layout, depot, s_shape(layout, stops), depot) + 1e-9
        )


def test_tsp_is_deterministic(layout: Layout) -> None:
    stops = _sample(layout, 30, 7)
    assert tsp(layout, stops) == tsp(layout, list(reversed(stops)))


def test_tsp_beats_s_shape_on_average(layout: Layout) -> None:
    depot = layout.pack_station
    gains = []
    for seed in range(30):
        stops = _sample(layout, 12, seed)
        s = route_length(layout, depot, s_shape(layout, stops), depot)
        t = route_length(layout, depot, tsp(layout, stops), depot)
        gains.append(1 - t / s)
    assert sum(gains) / len(gains) > 0.03


def test_batches_respect_cart_limits_and_cover_all_orders(layout: Layout) -> None:
    rng = random.Random(3)
    reqs = [
        PickRequest(f"O{i}", n, tuple(rng.sample(list(layout.bins), n)))
        for i, n in enumerate(rng.choices(range(1, 9), k=40))
    ]
    limits = BatchLimits(max_orders=4, max_lines=12)
    batches = batch_orders(layout, reqs, limits)
    lines = {r.order_id: r.lines for r in reqs}
    assert sorted(o for b in batches for o in b) == sorted(r.order_id for r in reqs)
    for b in batches:
        assert len(b) <= limits.max_orders
        assert len(b) == 1 or sum(lines[o] for o in b) <= limits.max_lines
    assert batches[0][0] == "O0"  # the oldest order seeds the first tour


def test_single_orders_is_one_tour_per_order(layout: Layout) -> None:
    reqs = [PickRequest(f"O{i}", 1, ()) for i in range(5)]
    assert single_orders(layout, reqs) == [[f"O{i}"] for i in range(5)]
