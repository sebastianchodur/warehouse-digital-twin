"""Pick-route sequencing and order batching.

Baselines (what many warehouses do without a solver):
  s_shape        visit aisles with picks left to right, up one aisle and down
                 the next
  single orders  one picker tour per order

Solvers:
  tsp            OR-Tools routing over the exact aisle distances. Greedy descent
                 from the cheapest-arc start, which is deterministic. The S-shape
                 tour is also evaluated and the shorter one is returned, so the
                 solver is never worse than the baseline.
  batch_orders   seed-and-grow batching: start with the oldest order, add the
                 order that lengthens the tour least, until the cart is full.

All legs use `Layout.travel`, the same distance the simulation uses.
"""

import itertools
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from ortools.constraint_solver import pywrapcp, routing_enums_pb2

from twin.domain import StorageBin
from twin.layout import Layout, Loc

Sequencer = Callable[[Layout, Sequence[StorageBin]], list[StorageBin]]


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


def tsp(layout: Layout, bins: Sequence[StorageBin]) -> list[StorageBin]:
    """Shortest tour from the pack station through all stops and back."""
    stops = sorted(set(bins), key=lambda b: b.id)
    baseline = s_shape(layout, stops)
    if len(stops) <= 2:
        return baseline
    depot = layout.pack_station
    pts = [depot, *(layout.bin_loc(b) for b in stops)]
    # Decimetres as integers; OR-Tools needs integer arc costs.
    matrix = [[round(layout.travel(a, b) * 10) for b in pts] for a in pts]
    manager = pywrapcp.RoutingIndexManager(len(pts), 1, 0)
    model = pywrapcp.RoutingModel(manager)
    cost = model.RegisterTransitMatrix(matrix)
    model.SetArcCostEvaluatorOfAllVehicles(cost)
    params = pywrapcp.DefaultRoutingSearchParameters()
    params.first_solution_strategy = routing_enums_pb2.FirstSolutionStrategy.PATH_CHEAPEST_ARC
    params.local_search_metaheuristic = routing_enums_pb2.LocalSearchMetaheuristic.GREEDY_DESCENT
    solution = model.SolveWithParameters(params)
    if solution is None:
        return baseline
    order: list[StorageBin] = []
    index = model.Start(0)
    while not model.IsEnd(index):
        node = manager.IndexToNode(index)
        if node:
            order.append(stops[node - 1])
        index = solution.Value(model.NextVar(index))
    if route_length(layout, depot, order, depot) <= route_length(layout, depot, baseline, depot):
        return order
    return baseline


@dataclass(frozen=True)
class BatchLimits:
    """Cart capacity for one picker tour."""

    max_orders: int = 4
    max_lines: int = 24


@dataclass(frozen=True)
class PickRequest:
    """An order as the batcher sees it: its id, line count and the bins it will likely visit."""

    order_id: str
    lines: int
    bins: tuple[StorageBin, ...]


def _tour(layout: Layout, bins: Sequence[StorageBin]) -> float:
    return route_length(layout, layout.pack_station, s_shape(layout, bins), layout.pack_station)


def batch_orders(
    layout: Layout, requests: Sequence[PickRequest], limits: BatchLimits = BatchLimits()
) -> list[list[str]]:
    """Group orders into picker tours. Input order is the priority order (oldest first)."""
    pool = list(requests)
    batches: list[list[str]] = []
    while pool:
        seed = pool.pop(0)
        batch, bins, lines = [seed], set(seed.bins), seed.lines
        while len(batch) < limits.max_orders:
            base = _tour(layout, list(bins))
            best: tuple[float, int] | None = None
            for i, r in enumerate(pool):
                if lines + r.lines > limits.max_lines:
                    continue
                added = _tour(layout, list(bins | set(r.bins))) - base
                if best is None or added < best[0]:
                    best = (added, i)
            if best is None:
                break
            r = pool.pop(best[1])
            batch.append(r)
            bins |= set(r.bins)
            lines += r.lines
        batches.append([r.order_id for r in batch])
    return batches


Batcher = Callable[[Layout, Sequence[PickRequest]], list[list[str]]]


def single_orders(layout: Layout, requests: Sequence[PickRequest]) -> list[list[str]]:
    """Baseline: one tour per order."""
    return [[r.order_id] for r in requests]
