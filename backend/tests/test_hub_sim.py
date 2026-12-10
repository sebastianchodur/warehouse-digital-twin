import itertools

import pytest

from twin.datagen import DemandConfig, make_dataset
from twin.domain import Direction
from twin.layout import Layout
from twin.sim.hub import run_hub
from twin.sim.kpi import KPI_NAMES


@pytest.mark.parametrize("seed", [1, 3, 4, 8])
def test_day_runs_without_invariant_violations(layout: Layout, seed: int) -> None:
    r = run_hub(layout, make_dataset(seed, layout))
    assert r.violations == []
    assert all(o.loaded_at is not None for o in r.orders)
    assert all(t.departed_at is not None for t in r.trucks)
    assert r.counters.get("putaway_no_space", 0) == 0


def test_same_seed_gives_identical_results(layout: Layout) -> None:
    a = run_hub(layout, make_dataset(4, layout))
    b = run_hub(layout, make_dataset(4, layout))
    assert a.final == b.final
    assert [s.values for s in a.samples] == [s.values for s in b.samples]


def test_kpis_are_sampled_through_the_day(layout: Layout) -> None:
    r = run_hub(layout, make_dataset(2, layout))
    assert len(r.samples) > 150
    assert set(r.samples[-1].values) == set(KPI_NAMES)
    times = [s.t_s for s in r.samples]
    assert times == sorted(times)


def test_dock_doors_never_hold_two_trucks(layout: Layout) -> None:
    r = run_hub(layout, make_dataset(4, layout))
    by_door: dict[str, list[tuple[float, float]]] = {}
    for t in r.trucks:
        assert t.door is not None and t.door_at is not None and t.departed_at is not None
        by_door.setdefault(t.door, []).append((t.door_at, t.departed_at))
    for spans in by_door.values():
        spans.sort()
        for (_, end), (start, _) in itertools.pairwise(spans):
            assert start >= end


def test_a_late_outbound_truck_makes_its_orders_late(layout: Layout) -> None:
    base = make_dataset(2, layout, cfg=DemandConfig(disruptions=False))
    truck = next(a for a in base.appointments if a.direction is Direction.OUTBOUND)
    late = truck.model_copy(update={"arrival_s": truck.arrival_s + 3 * 3600})
    data = base.model_copy(
        update={"appointments": tuple(late if a.id == truck.id else a for a in base.appointments)}
    )
    r_base, r_late = run_hub(layout, base), run_hub(layout, data)
    affected = [o for o in r_late.orders if o.order.appointment_id == truck.id]
    assert affected and all(o.on_time is False for o in affected)
    assert r_late.final["on_time_pct"] < r_base.final["on_time_pct"]  # type: ignore[operator]


def test_stock_is_conserved(layout: Layout) -> None:
    """Units at the end = initial + received - picked."""
    from twin.sim.hub import HubSim

    data = make_dataset(1, layout)
    sim = HubSim(layout, data)
    r = sim.run()
    initial = sum(h.qty for h in data.initial_hus)
    received = sum(h.qty for d in data.inbound for h in d.hus)
    ordered = sum(ln.qty for o in data.orders for ln in o.lines)
    picked = ordered - r.counters.get("short_units", 0)
    remaining = sum(h.qty for h in sim.bin_hu.values() if h is not None)
    assert remaining == initial + received - picked
