"""Delivery tours from a depot: vehicle routing with capacities and time windows.

Baselines
  booking_order     stops in the order customers booked, trucks filled one
                    after another; the way many small carriers plan by hand
  nearest_neighbour each truck drives to the closest open stop that still fits

Solver
  plan_tours        OR-Tools routing. Objective: road kilometres, plus a fixed
                    cost per truck used, plus a penalty per minute of lateness
                    (soft time windows, so a late stop is visible rather than
                    silently dropped). Greedy descent keeps it deterministic.

`evaluate` computes the plan's KPIs with planned travel times; the simulation
adds random variation on top.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from ortools.constraint_solver import pywrapcp, routing_enums_pb2

from twin.domain import DeliveryStop

Travel = Callable[[str, str], float]

LATE_COST_PER_MIN = 2_000  # in metres: one minute late weighs like 2 km of driving
TRUCK_FIXED_COST_M = 30_000  # using a truck weighs like 30 km


@dataclass(frozen=True)
class Truck:
    id: str
    depot: str
    capacity: int
    start_s: float
    end_s: float


@dataclass(frozen=True)
class TourPlan:
    tours: dict[str, tuple[str, ...]]  # truck id -> stop ids in driving order
    unassigned: tuple[str, ...] = ()
    method: str = ""


@dataclass(frozen=True)
class StopVisit:
    stop_id: str
    truck_id: str
    arrival_s: float
    start_s: float
    late_s: float


@dataclass(frozen=True)
class TourKpis:
    km: float
    trucks_used: int
    stops: int
    late_stops: int
    late_min: float
    on_time_pct: float
    unassigned: int
    visits: tuple[StopVisit, ...]


def service_s(stop: DeliveryStop, per_stop: float, per_pallet: float) -> float:
    return per_stop + per_pallet * stop.pallets


def evaluate(
    plan: TourPlan,
    stops: Sequence[DeliveryStop],
    trucks: Sequence[Truck],
    duration: Travel,
    distance: Travel,
    per_stop: float,
    per_pallet: float,
) -> TourKpis:
    by_id = {s.id: s for s in stops}
    truck_by_id = {t.id: t for t in trucks}
    km = 0.0
    visits = []
    for tid, seq in plan.tours.items():
        if not seq:
            continue
        truck = truck_by_id[tid]
        t, here = truck.start_s, truck.depot
        for sid in seq:
            s = by_id[sid]
            t += duration(here, s.node_id)
            km += distance(here, s.node_id) / 1000
            start = max(t, s.window_start_s)
            visits.append(StopVisit(sid, tid, t, start, max(0.0, t - s.window_end_s)))
            t = start + service_s(s, per_stop, per_pallet)
            here = s.node_id
        km += distance(here, truck.depot) / 1000
    late = [v for v in visits if v.late_s > 0]
    n = len(visits)
    return TourKpis(
        km=km,
        trucks_used=sum(1 for seq in plan.tours.values() if seq),
        stops=n,
        late_stops=len(late),
        late_min=sum(v.late_s for v in late) / 60,
        on_time_pct=100.0 * (n - len(late)) / n if n else 100.0,
        unassigned=len(plan.unassigned),
        visits=tuple(visits),
    )


def _fill(order: Sequence[DeliveryStop], trucks: Sequence[Truck]) -> TourPlan:
    tours: dict[str, list[str]] = {t.id: [] for t in trucks}
    load = dict.fromkeys(tours, 0)
    unassigned = []
    k = 0
    for s in order:
        while k < len(trucks) and load[trucks[k].id] + s.pallets > trucks[k].capacity:
            k += 1
        if k == len(trucks):
            unassigned.append(s.id)
            continue
        tours[trucks[k].id].append(s.id)
        load[trucks[k].id] += s.pallets
    return TourPlan({k: tuple(v) for k, v in tours.items()}, tuple(unassigned), "booking order")


def booking_order(stops: Sequence[DeliveryStop], trucks: Sequence[Truck], **_: object) -> TourPlan:
    return _fill(sorted(stops, key=lambda s: (s.booked_s, s.id)), trucks)


def nearest_neighbour(
    stops: Sequence[DeliveryStop], trucks: Sequence[Truck], *, distance: Travel, **_: object
) -> TourPlan:
    open_ = sorted(stops, key=lambda s: s.id)
    tours: dict[str, tuple[str, ...]] = {}
    for truck in trucks:
        here, load, seq = truck.depot, 0, []
        while True:
            fits = [s for s in open_ if load + s.pallets <= truck.capacity]
            if not fits:
                break
            nxt = min(fits, key=lambda s: (distance(here, s.node_id), s.id))
            seq.append(nxt.id)
            open_.remove(nxt)
            load += nxt.pallets
            here = nxt.node_id
        tours[truck.id] = tuple(seq)
    return TourPlan(tours, tuple(s.id for s in open_), "nearest neighbour")


def plan_tours(
    stops: Sequence[DeliveryStop],
    trucks: Sequence[Truck],
    *,
    duration: Travel,
    distance: Travel,
    per_stop: float,
    per_pallet: float,
) -> TourPlan:
    if not stops:
        return TourPlan({t.id: () for t in trucks}, (), "or-tools")
    stops = sorted(stops, key=lambda s: s.id)
    depot = trucks[0].depot
    nodes = [depot, *(s.node_id for s in stops)]
    n = len(nodes)
    dist = [[round(distance(a, b)) for b in nodes] for a in nodes]
    serv = [0.0, *(service_s(s, per_stop, per_pallet) for s in stops)]
    time = [[round(duration(a, b) + serv[i]) for b in nodes] for i, a in enumerate(nodes)]
    manager = pywrapcp.RoutingIndexManager(n, len(trucks), 0)
    model = pywrapcp.RoutingModel(manager)
    model.SetArcCostEvaluatorOfAllVehicles(model.RegisterTransitMatrix(dist))
    model.SetFixedCostOfAllVehicles(TRUCK_FIXED_COST_M)
    demand = [0, *(s.pallets for s in stops)]
    cap = model.RegisterUnaryTransitVector(demand)
    model.AddDimensionWithVehicleCapacity(cap, 0, [t.capacity for t in trucks], True, "load")
    horizon = int(max(t.end_s for t in trucks) + 6 * 3600)
    time_cb = model.RegisterTransitMatrix(time)
    model.AddDimension(time_cb, 4 * 3600, horizon, False, "time")
    td = model.GetDimensionOrDie("time")
    for i, s in enumerate(stops, start=1):
        idx = manager.NodeToIndex(i)
        td.CumulVar(idx).SetMin(round(s.window_start_s))
        td.SetCumulVarSoftUpperBound(idx, round(s.window_end_s), round(LATE_COST_PER_MIN / 60))
        model.AddDisjunction([idx], 10_000_000)
    for v, t in enumerate(trucks):
        td.CumulVar(model.Start(v)).SetRange(round(t.start_s), round(t.start_s) + 3600)
        td.SetCumulVarSoftUpperBound(model.End(v), round(t.end_s), round(LATE_COST_PER_MIN / 60))
    params = pywrapcp.DefaultRoutingSearchParameters()
    params.first_solution_strategy = (
        routing_enums_pb2.FirstSolutionStrategy.PARALLEL_CHEAPEST_INSERTION
    )
    params.local_search_metaheuristic = routing_enums_pb2.LocalSearchMetaheuristic.GREEDY_DESCENT
    sol = model.SolveWithParameters(params)
    if sol is None:
        raise RuntimeError("tour planning found no solution")
    tours: dict[str, tuple[str, ...]] = {}
    assigned = set()
    for v, t in enumerate(trucks):
        seq = []
        idx = sol.Value(model.NextVar(model.Start(v)))
        while not model.IsEnd(idx):
            node = manager.IndexToNode(idx)
            seq.append(stops[node - 1].id)
            assigned.add(stops[node - 1].id)
            idx = sol.Value(model.NextVar(idx))
        tours[t.id] = tuple(seq)
    return TourPlan(tours, tuple(s.id for s in stops if s.id not in assigned), "or-tools")
