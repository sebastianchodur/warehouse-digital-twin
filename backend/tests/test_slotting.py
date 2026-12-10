import pytest

from twin.datagen import DemandConfig, make_dataset
from twin.domain import Dataset
from twin.layout import Layout
from twin.opt.slotting import apply_plan, optimize_slotting
from twin.sim.hub import run_hub

CFG = DemandConfig(disruptions=False)


@pytest.fixture(scope="module")
def setup(layout: Layout) -> tuple[Dataset, list]:  # type: ignore[type-arg]
    history = [o for day in (1, 2, 3) for o in make_dataset(11, layout, day=day, cfg=CFG).orders]
    return make_dataset(11, layout, day=4, cfg=CFG), history


def test_plan_is_feasible(layout: Layout, setup) -> None:  # type: ignore[no-untyped-def]
    data, history = setup
    plan = optimize_slotting(layout, data.products, data.initial_hus, history, 3)
    bins = {b.id: b for b in layout.bins}
    weight = {p.id: p.hu_weight_kg for p in data.products}
    placed = list(plan.placement.values())
    assert len(placed) == len(set(placed)) == len(data.initial_hus)
    for hu in data.initial_hus:
        assert weight[hu.product_id] <= bins[plan.placement[hu.id]].max_weight_kg
    assert plan.expected_m_per_line_after < plan.expected_m_per_line_before


def test_move_limit_is_respected_and_still_helps(layout: Layout, setup) -> None:  # type: ignore[no-untyped-def]
    data, history = setup
    plan = optimize_slotting(layout, data.products, data.initial_hus, history, 3, max_moves=80)
    assert 0 < len(plan.moves) <= 80
    assert plan.expected_reduction_pct > 0
    for m in plan.moves:
        assert plan.placement[m.hu_id] == m.to_bin != m.from_bin


def test_deterministic(layout: Layout, setup) -> None:  # type: ignore[no-untyped-def]
    data, history = setup
    a = optimize_slotting(layout, data.products, data.initial_hus, history, 3, affinity_weight=1.0)
    b = optimize_slotting(layout, data.products, data.initial_hus, history, 3, affinity_weight=1.0)
    assert a.moves == b.moves


def test_held_out_day_walks_less_in_simulation(layout: Layout, setup) -> None:  # type: ignore[no-untyped-def]
    data, history = setup
    plan = optimize_slotting(layout, data.products, data.initial_hus, history, 3)
    moved = data.model_copy(update={"initial_hus": apply_plan(data.initial_hus, plan)})
    before, after = run_hub(layout, data), run_hub(layout, moved)
    assert after.violations == []
    assert after.final["avg_pick_travel_m"] < before.final["avg_pick_travel_m"]  # type: ignore[operator]
