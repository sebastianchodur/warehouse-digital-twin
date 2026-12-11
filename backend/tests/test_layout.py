import itertools
import random

import networkx as nx

from twin.layout import Layout, Loc


def test_default_layout_size(layout: Layout) -> None:
    assert len(layout.bins) == 8 * 2 * 42 * 3
    assert len({b.id for b in layout.bins}) == len(layout.bins)
    assert len(layout.doors) == 3


def test_bins_on_both_sides_share_the_aisle_access_point(layout: Layout) -> None:
    by_key = {(b.aisle, b.side, b.bay, b.level): b for b in layout.bins}
    left, right = by_key[(2, "L", 10, 0)], by_key[(2, "R", 10, 0)]
    assert layout.travel(layout.bin_loc(left), layout.bin_loc(right)) == 0


def _graph(layout: Layout) -> tuple[nx.Graph, dict[Loc, str]]:
    """Explicit aisle graph: every bay position in every aisle plus both cross-aisles."""
    g = nx.Graph()
    ys = sorted({b.y for b in layout.bins})
    for a, _x in enumerate(layout.aisle_x):
        stops = [0.0, *ys, layout.length]
        for y1, y2 in itertools.pairwise(stops):
            g.add_edge((a, y1), (a, y2), weight=y2 - y1)
    for x1, x2 in itertools.pairwise(range(len(layout.aisle_x))):
        dx = layout.aisle_x[x2] - layout.aisle_x[x1]
        g.add_edge((x1, 0.0), (x2, 0.0), weight=dx)
        g.add_edge((x1, layout.length), (x2, layout.length), weight=dx)
    return g, {}


def test_closed_form_matches_graph_search(layout: Layout) -> None:
    g, _ = _graph(layout)
    rng = random.Random(1)
    bins = rng.sample(list(layout.bins), 60)
    for a, b in itertools.combinations(bins[:30], 2):
        expected = nx.dijkstra_path_length(g, (a.aisle, a.y), (b.aisle, b.y))
        assert abs(layout.travel(layout.bin_loc(a), layout.bin_loc(b)) - expected) < 1e-6


def test_front_area_distance_leaves_aisle_at_front(layout: Layout) -> None:
    b = layout.bins[0]
    door = layout.door_loc(layout.doors[0])
    expected = b.y + abs(b.x - door.x) + abs(door.y)
    assert layout.travel(layout.bin_loc(b), door) == expected
    assert layout.travel(door, layout.bin_loc(b)) == expected


def test_distance_is_a_metric(layout: Layout) -> None:
    rng = random.Random(2)
    locs = [layout.bin_loc(b) for b in rng.sample(list(layout.bins), 25)]
    locs += [layout.door_loc(d) for d in layout.doors] + [layout.pack_station]
    for p, q, r in itertools.islice(itertools.permutations(locs, 3), 3000):
        assert abs(layout.travel(p, q) - layout.travel(q, p)) < 1e-9
        assert layout.travel(p, r) <= layout.travel(p, q) + layout.travel(q, r) + 1e-9


def test_path_length_matches_travel(layout) -> None:  # type: ignore[no-untyped-def]
    import itertools

    from twin.layout import Loc

    door = layout.door_loc(layout.doors[0])
    for a in (layout.bin_loc(layout.bins[0]), layout.bin_loc(layout.bins[-1]), door):
        for b in (layout.bin_loc(layout.bins[700]), layout.pack_station, door):
            pts = layout.path(a, b)
            length = sum(abs(p[0] - q[0]) + abs(p[1] - q[1]) for p, q in itertools.pairwise(pts))
            assert abs(length - layout.travel(a, b)) < 1e-6
            assert layout.point_on_path(a, b, 0.0) == (a.x, a.y)
            end = layout.point_on_path(a, b, 1.0)
            assert abs(end[0] - pts[-1][0]) < 1e-9 and abs(end[1] - pts[-1][1]) < 1e-9
    assert isinstance(door, Loc)
