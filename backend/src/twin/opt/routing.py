"""Pick-route sequencing.

`s_shape` is the baseline that many warehouses use without a solver: visit the
aisles with picks from left to right, walking up one aisle and down the next.
Legs between consecutive stops use the exact shortest path from the layout.
"""

import itertools
from collections.abc import Sequence

from twin.domain import StorageBin
from twin.layout import Layout, Loc


def s_shape(layout: Layout, bins: Sequence[StorageBin]) -> list[StorageBin]:
    """Order stops aisle by aisle, alternating direction (up, down, up, ...)."""
    by_aisle: dict[int, list[StorageBin]] = {}
    for b in bins:
        by_aisle.setdefault(b.aisle, []).append(b)
    route: list[StorageBin] = []
    for k, aisle in enumerate(sorted(by_aisle)):
        stops = sorted(by_aisle[aisle], key=lambda b: (b.y, b.id))
        route.extend(stops if k % 2 == 0 else reversed(stops))
    return route


def route_length(layout: Layout, start: Loc, stops: Sequence[StorageBin], end: Loc) -> float:
    """Total distance of a tour start -> stops in order -> end."""
    pts = [start, *(layout.bin_loc(b) for b in stops), end]
    return sum(layout.travel(a, b) for a, b in itertools.pairwise(pts))
