"""Slotting: which storage bin each handling unit should occupy.

Model
  Each bin has a pick cost: the round trip from the pack station plus lift
  time expressed as walking metres. Each handling unit has a value: the
  order lines per day of its product (learned from order history) divided by
  the number of handling units of that product. Placing high-value units in
  cheap bins cuts walking (a cube-per-order-index style policy).

  Affinity (optional, `affinity_weight` > 0): products that are often ordered
  together are clustered, each cluster gets a home aisle, and placing a unit
  away from its home aisle costs extra. This keeps an order's lines close.

  Moves cost labour, so `max_moves` limits how many units may move. A move
  penalty is added to every arc that changes a unit's bin, and a binary search
  over that penalty finds the best plan within the limit.

Solver
  Min-cost flow (OR-Tools) from units to bins, bins with capacity one, arcs only
  where the bin can carry the unit's weight. This is an exact assignment for the
  linear cost above. The full problem with affinity between pairs of units is a
  quadratic assignment problem; the home-aisle term is a linear approximation of
  it, so the result is a heuristic for that problem, not an optimum.
"""

import itertools
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
from ortools.graph.python import min_cost_flow

from twin.domain import HandlingUnit, OutboundOrder, Product, StorageBin
from twin.layout import Layout

COST_SCALE = 100  # cost units per metre-line, so the flow can use integers


@dataclass(frozen=True)
class Move:
    hu_id: str
    product_id: str
    from_bin: str
    to_bin: str


@dataclass(frozen=True)
class SlottingPlan:
    moves: tuple[Move, ...]
    placement: dict[str, str]  # handling unit -> bin after the moves
    expected_m_per_line_before: float
    expected_m_per_line_after: float
    move_travel_m: float
    affinity_weight: float

    @property
    def expected_reduction_pct(self) -> float:
        before, after = self.expected_m_per_line_before, self.expected_m_per_line_after
        return 100.0 * (before - after) / before if before else 0.0


def bin_costs(layout: Layout, bins: Sequence[StorageBin]) -> np.ndarray:
    """Expected metres for one pick in each bin: round trip plus lift time as walking."""
    lift_m = layout.lift_s_per_level * layout.picker_speed
    pack = layout.pack_station
    return np.array(
        [2 * layout.travel(pack, layout.bin_loc(b)) + 2 * b.level * lift_m for b in bins]
    )


def velocity(history: Sequence[OutboundOrder], days: int) -> dict[str, float]:
    """Order lines per day for each product."""
    c = Counter(line.product_id for o in history for line in o.lines)
    return {p: n / days for p, n in c.items()}


def affinity_clusters(
    history: Sequence[OutboundOrder], vel: dict[str, float], max_size: int, min_lift: float = 2.0
) -> dict[str, int]:
    """Greedy clustering by lift: how much more often two products share an order than by chance."""
    orders = len(history)
    pair = Counter(
        p
        for o in history
        for p in itertools.combinations(sorted({line.product_id for line in o.lines}), 2)
    )
    freq = Counter(line.product_id for o in history for line in o.lines)
    scored = []
    for (a, b), n in pair.items():
        if n < 3:
            continue
        lift = n * orders / (freq[a] * freq[b])
        if lift >= min_lift:
            scored.append((-n * lift, a, b))
    scored.sort()
    cluster = {p: i for i, p in enumerate(sorted(vel))}
    members = {i: [p] for p, i in cluster.items()}
    for _, a, b in scored:
        ca, cb = cluster.get(a), cluster.get(b)
        if ca is None or cb is None or ca == cb or len(members[ca]) + len(members[cb]) > max_size:
            continue
        for p in members.pop(cb):
            cluster[p] = ca
            members[ca].append(p)
    return cluster


def _home_aisles(cluster: dict[str, int], vel: dict[str, float], aisles: int) -> dict[int, int]:
    """Spread clusters over aisles so every aisle gets a similar share of picks (fastest first)."""
    total: dict[int, float] = {}
    for p, c in cluster.items():
        total[c] = total.get(c, 0.0) + vel.get(p, 0.0)
    load = [0.0] * aisles
    home = {}
    for c in sorted(total, key=lambda c: (-total[c], c)):
        a = min(range(aisles), key=lambda i: (load[i], i))
        home[c] = a
        load[a] += total[c]
    return home


def optimize_slotting(
    layout: Layout,
    products: Sequence[Product],
    hus: Sequence[HandlingUnit],
    history: Sequence[OutboundOrder],
    history_days: int,
    *,
    max_moves: int | None = None,
    affinity_weight: float = 0.0,
) -> SlottingPlan:
    bins = list(layout.bins)
    bin_index = {b.id: i for i, b in enumerate(bins)}
    cost_b = bin_costs(layout, bins)
    weight_b = np.array([b.max_weight_kg for b in bins])
    aisle_x = np.array([b.x for b in bins])
    by_id = {p.id: p for p in products}
    vel = velocity(history, history_days)
    units = [h for h in hus if h.bin_id is not None]
    per_product = Counter(h.product_id for h in units)
    value = np.array([vel.get(h.product_id, 0.0) / per_product[h.product_id] for h in units])
    weight_h = np.array([by_id[h.product_id].hu_weight_kg for h in units])
    current = np.array([bin_index[h.bin_id] for h in units if h.bin_id is not None])

    arc_cost = value[:, None] * cost_b[None, :]
    if affinity_weight > 0:
        cluster = affinity_clusters(history, vel, max_size=len(bins) // len(layout.aisle_x) // 2)
        home = _home_aisles(cluster, vel, len(layout.aisle_x))
        home_x = np.array(
            [
                layout.aisle_x[home[cluster[h.product_id]]] if h.product_id in cluster else np.nan
                for h in units
            ]
        )
        away = np.abs(aisle_x[None, :] - home_x[:, None])
        away = np.nan_to_num(away, nan=0.0)
        arc_cost = arc_cost + affinity_weight * value[:, None] * 2 * away
    feasible = weight_h[:, None] <= weight_b[None, :] + 1e-9
    base = np.rint(arc_cost * COST_SCALE).astype(np.int64)

    def solve(penalty: int) -> np.ndarray:
        cost = base + penalty
        cost[np.arange(len(units)), current] -= penalty
        hi, bi = np.nonzero(feasible)
        n_h, n_b = len(units), len(bins)
        sink = n_h + n_b
        flow = min_cost_flow.SimpleMinCostFlow()
        flow.add_arcs_with_capacity_and_unit_cost(
            hi.astype(np.int32),
            (n_h + bi).astype(np.int32),
            np.ones(len(hi), np.int64),
            cost[hi, bi],
        )
        flow.add_arcs_with_capacity_and_unit_cost(
            np.arange(n_h, n_h + n_b, dtype=np.int32),
            np.full(n_b, sink, np.int32),
            np.ones(n_b, np.int64),
            np.zeros(n_b, np.int64),
        )
        flow.set_nodes_supplies(np.arange(n_h, dtype=np.int32), np.ones(n_h, np.int64))
        flow.set_node_supply(sink, -n_h)
        if flow.solve() != flow.OPTIMAL:
            raise RuntimeError("slotting flow is infeasible")
        target = np.empty(n_h, np.int64)
        for a in range(len(hi)):
            if flow.flow(a):
                target[hi[a]] = bi[a]
        return target

    # A penalty of 1 keeps units in place when moving them would gain nothing.
    target = solve(1)
    if max_moves is not None and int((target != current).sum()) > max_moves:
        lo, hi_p = 1, int(base.max()) + 1
        best = solve(hi_p)
        while hi_p - lo > 1:
            mid = (lo + hi_p) // 2
            t = solve(mid)
            if int((t != current).sum()) <= max_moves:
                hi_p, best = mid, t
            else:
                lo = mid
        target = best

    moves = tuple(
        Move(h.id, h.product_id, bins[current[i]].id, bins[target[i]].id)
        for i, h in enumerate(units)
        if target[i] != current[i]
    )
    lines = value.sum()
    move_m = sum(
        layout.travel(layout.bin_loc(bins[current[i]]), layout.bin_loc(bins[target[i]]))
        for i in range(len(units))
        if target[i] != current[i]
    )
    return SlottingPlan(
        moves=moves,
        placement={h.id: bins[target[i]].id for i, h in enumerate(units)},
        expected_m_per_line_before=float((value * cost_b[current]).sum() / lines) if lines else 0.0,
        expected_m_per_line_after=float((value * cost_b[target]).sum() / lines) if lines else 0.0,
        move_travel_m=float(move_m),
        affinity_weight=affinity_weight,
    )


def apply_plan(hus: Sequence[HandlingUnit], plan: SlottingPlan) -> tuple[HandlingUnit, ...]:
    """Handling units after the moves (the move list is executed before the shift starts)."""
    return tuple(h.model_copy(update={"bin_id": plan.placement.get(h.id, h.bin_id)}) for h in hus)
