"""Dock door scheduling.

Each truck at the hub is a job: it can start when it has arrived (release),
occupies one door for an estimated duration, and has a due time. Outbound
trucks are due at their planned departure plus the on-time tolerance and
weigh ten times more than inbound trucks, whose goods are only needed later.

Baseline
  fifo            first come, first served, the way most docks run

Solver
  schedule_docks  CP-SAT: one optional interval per job and door, NoOverlap per
                  door, objective = weighted lateness + waiting, in 10-second
                  units. It starts from the FIFO schedule as a hint, and a
                  deterministic time budget keeps results reproducible.

The hub simulation calls the solver whenever two or more trucks wait for a
door and uses only its first decision (rolling horizon), because estimates
change as the day goes on.
"""

from collections.abc import Sequence
from dataclasses import dataclass

from ortools.sat.python import cp_model

OUTBOUND_WEIGHT = 10
INBOUND_WEIGHT = 1


@dataclass(frozen=True)
class DockJob:
    id: str
    release_s: float
    duration_s: float
    due_s: float
    weight: int


@dataclass(frozen=True)
class DockSlot:
    door: int
    start_s: float


def evaluate(jobs: Sequence[DockJob], plan: dict[str, DockSlot]) -> dict[str, float]:
    wait = sum(plan[j.id].start_s - j.release_s for j in jobs)
    late = [max(0.0, plan[j.id].start_s + j.duration_s - j.due_s) for j in jobs]
    return {
        "wait_min": wait / 60,
        "late_min": sum(late) / 60,
        "weighted_late_min": sum(j.weight * x for j, x in zip(jobs, late, strict=True)) / 60,
        "late_jobs": float(sum(1 for x in late if x > 0)),
    }


def fifo(jobs: Sequence[DockJob], doors_free_s: Sequence[float]) -> dict[str, DockSlot]:
    free = list(doors_free_s)
    plan = {}
    for j in sorted(jobs, key=lambda j: (j.release_s, j.id)):
        door = min(range(len(free)), key=lambda d: (max(free[d], j.release_s), d))
        start = max(free[door], j.release_s)
        plan[j.id] = DockSlot(door, start)
        free[door] = start + j.duration_s
    return plan


def schedule_docks(
    jobs: Sequence[DockJob], doors_free_s: Sequence[float], *, budget: float = 2.0
) -> dict[str, DockSlot]:
    """Optimal or near-optimal schedule; falls back to FIFO if CP-SAT finds nothing."""
    if not jobs:
        return {}
    jobs = sorted(jobs, key=lambda j: j.id)
    t0 = min([*doors_free_s, *(j.release_s for j in jobs)])

    unit = 10.0

    def m(t: float) -> int:  # 10-second units from t0
        return round((t - t0) / unit)

    def length(j: DockJob) -> int:
        return max(1, round(j.duration_s / unit))

    horizon = max(m(f) for f in doors_free_s) + sum(length(j) for j in jobs)
    horizon += max(m(j.release_s) for j in jobs)
    model = cp_model.CpModel()
    per_door: list[list[cp_model.IntervalVar]] = [[] for _ in doors_free_s]
    starts, lits = {}, {}
    objective = []
    for j in jobs:
        dur = length(j)
        s = model.new_int_var(m(j.release_s), horizon, f"s_{j.id}")
        e = model.new_int_var(0, horizon + dur, f"e_{j.id}")
        model.add(e == s + dur)
        choice = []
        for d, free in enumerate(doors_free_s):
            lit = model.new_bool_var(f"x_{j.id}_{d}")
            model.add(s >= m(free)).only_enforce_if(lit)
            per_door[d].append(model.new_optional_interval_var(s, dur, e, lit, f"i_{j.id}_{d}"))
            choice.append(lit)
            lits[(j.id, d)] = lit
        model.add_exactly_one(choice)
        late = model.new_int_var(0, horizon + dur, f"late_{j.id}")
        model.add_max_equality(late, [0, e - m(j.due_s)])
        objective += [j.weight * late, s - m(j.release_s)]
        starts[j.id] = s
    for intervals in per_door:
        model.add_no_overlap(intervals)
    model.minimize(sum(objective))
    for jid, slot in fifo(jobs, doors_free_s).items():
        model.add_hint(starts[jid], m(slot.start_s))
        for d in range(len(doors_free_s)):
            model.add_hint(lits[(jid, d)], int(d == slot.door))
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = budget
    status = solver.solve(model)
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return fifo(jobs, doors_free_s)
    plan = {}
    for j in jobs:
        door = next(d for d in range(len(doors_free_s)) if solver.value(lits[(j.id, d)]))
        start = t0 + unit * solver.value(starts[j.id])
        plan[j.id] = DockSlot(door, max(start, j.release_s))
    return plan
