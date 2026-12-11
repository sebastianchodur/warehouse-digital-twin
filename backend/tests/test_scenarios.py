import itertools
import random

import pytest

from twin.opt.docks import DockJob, evaluate, fifo, schedule_docks
from twin.scenarios import ScenarioSpec, build, compare, run_scenario, summarize
from twin.sim.changes import Change
from twin.sim.changes import ChangeKind as K

LATE = ScenarioSpec(seed=15)  # OUT-1-BB-1 is about 2.8 hours late; known at 11:30
KNOWN_S = 5.5 * 3600


def _key(r):  # type: ignore[no-untyped-def]
    return r.kpis, [(t.id, t.arrived_s, t.departed_s, t.late_orders) for t in r.trucks]


@pytest.mark.parametrize("t_s", [3600.0, KNOWN_S, 12 * 3600.0])
def test_fork_equals_continue(t_s: float) -> None:
    """Stopping the live day at t and continuing gives the same day as running straight."""
    straight = run_scenario(LATE)
    sim = build(LATE)
    sim.run_until(t_s)
    continued = summarize(LATE, sim.run())
    assert _key(continued) == _key(straight)


def test_a_change_at_t_leaves_the_past_alone() -> None:
    base = run_scenario(LATE)
    fork = run_scenario(LATE.with_change(Change(kind=K.PICK_POLICY, at_s=KNOWN_S, option="batch")))
    before = [s for s in base.samples if s["t_s"] < KNOWN_S]
    assert before == [s for s in fork.samples if s["t_s"] < KNOWN_S]
    assert fork.kpis["avg_pick_travel_m"] < base.kpis["avg_pick_travel_m"]  # type: ignore[operator]


def test_spare_truck_saves_the_late_run() -> None:
    base = run_scenario(LATE)
    spare = run_scenario(
        LATE.with_change(Change(kind=K.SPARE_TRUCK, at_s=KNOWN_S, target="OUT-1-BB-1", value=60))
    )
    assert base.kpis["orders_late"] > 0  # type: ignore[operator]
    assert spare.kpis["orders_late"] == 0
    assert spare.kpis["spare_trucks"] == 1
    table = compare([base, spare], base.id)
    row = next(r for r in table["rows"] if r["kpi"] == "orders_late")
    assert row["values"][spare.id]["diff"] == -base.kpis["orders_late"]  # type: ignore[operator]
    assert row["values"][spare.id]["better"] is True


def test_impossible_changes_are_reported_not_applied() -> None:
    r = run_scenario(
        LATE.with_change(
            Change(kind=K.REPLAN_TOURS, at_s=8 * 3600),  # tours started at 07:00
            Change(kind=K.SPARE_TRUCK, at_s=KNOWN_S, target="IN-1-1", value=60),
            Change(kind=K.DOCK_POLICY, at_s=KNOWN_S, option="magic"),
        )
    )
    assert [o.startswith("not applied") for _, o in r.applied] == [True, True, True]


def test_scenario_id_is_stable_and_specific() -> None:
    a = LATE.with_change(Change(kind=K.EXTRA_FORKLIFT, at_s=100, value=1))
    assert (
        a.id
        == ScenarioSpec(seed=15).with_change(Change(kind=K.EXTRA_FORKLIFT, at_s=100, value=1)).id
    )
    assert a.id != LATE.id


def test_road_delay_and_replan_before_tours_start() -> None:
    slow = LATE.with_change(Change(kind=K.ROAD_DELAY, at_s=0, target="BA>BA:Skalica", value=2.0))
    replanned = slow.with_change(Change(kind=K.REPLAN_TOURS, at_s=1800))
    a, b = run_scenario(slow), run_scenario(replanned)
    assert [o for _, o in b.applied] == ["ok", "ok"]
    assert b.kpis["delivery_late_min"] <= a.kpis["delivery_late_min"]  # type: ignore[operator]


def _random_jobs(seed: int, n: int) -> list[DockJob]:
    rng = random.Random(seed)
    jobs = []
    for i in range(n):
        rel = rng.uniform(0, 4 * 3600)
        dur = rng.uniform(600, 3600)
        out = rng.random() < 0.5
        due = rel + dur + rng.uniform(0, 2 * 3600)
        jobs.append(DockJob(f"J{i}", rel, dur, due, 10 if out else 1))
    return jobs


@pytest.mark.parametrize("seed", range(5))
def test_dock_schedule_is_feasible_and_not_worse_than_fifo(seed: int) -> None:
    jobs = _random_jobs(seed, 10)
    doors = [0.0, 0.0]
    plan = schedule_docks(jobs, doors)
    assert plan == schedule_docks(jobs, doors)  # deterministic
    by_door: dict[int, list[tuple[float, float]]] = {}
    for j in jobs:
        slot = plan[j.id]
        assert slot.start_s >= j.release_s - 1e-6
        by_door.setdefault(slot.door, []).append((slot.start_s, slot.start_s + j.duration_s))
    for spans in by_door.values():
        spans.sort()
        for (_, end), (start, _) in itertools.pairwise(spans):
            assert start >= end - 10  # 10-second units inside the solver
    cost = evaluate(jobs, plan)
    base = evaluate(jobs, fifo(jobs, doors))
    assert cost["weighted_late_min"] + cost["wait_min"] <= (
        base["weighted_late_min"] + base["wait_min"] + len(jobs) / 6
    )
