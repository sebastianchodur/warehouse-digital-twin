from collections import Counter

from twin.datagen import DemandConfig, make_dataset
from twin.layout import Layout


def test_same_seed_same_dataset(layout: Layout) -> None:
    assert make_dataset(5, layout) == make_dataset(5, layout)
    assert make_dataset(5, layout) != make_dataset(6, layout)


def test_abc_split_is_pareto_like(layout: Layout) -> None:
    d = make_dataset(1, layout)
    share = Counter(p.abc.value for p in d.products)
    assert 0.10 <= share["A"] / len(d.products) <= 0.30
    total = sum(p.lines_per_day for p in d.products)
    a_lines = sum(p.lines_per_day for p in d.products if p.abc.value == "A")
    assert 0.75 <= a_lines / total <= 0.85


def test_orders_ship_on_a_truck_to_their_customer_site(layout: Layout) -> None:
    d = make_dataset(2, layout)
    trucks = {a.id: a for a in d.appointments}
    site = {c.id: c.site_id for c in d.customers}
    for o in d.orders:
        assert trucks[o.appointment_id].site_id == site[o.customer_id]
        assert len({ln.product_id for ln in o.lines}) == len(o.lines)
        departure = trucks[o.appointment_id].planned_departure_s
        assert departure is not None and o.release_s <= departure


def test_initial_stock_respects_bins(layout: Layout) -> None:
    d = make_dataset(3, layout)
    bins = {b.id: b for b in layout.bins}
    weight = {p.id: p.hu_weight_kg for p in d.products}
    used = [h.bin_id for h in d.initial_hus]
    assert len(used) == len(set(used))
    for h in d.initial_hus:
        assert h.bin_id is not None
        assert weight[h.product_id] <= bins[h.bin_id].max_weight_kg


def test_parts_use_independent_streams(layout: Layout) -> None:
    """Turning disruptions off must not change products, stock or orders that were not disrupted."""
    with_x = make_dataset(3, layout)
    without = make_dataset(3, layout, cfg=DemandConfig(disruptions=False))
    assert with_x.products == without.products
    assert with_x.initial_hus == without.initial_hus
    rush = {x.target_id for x in with_x.disruptions if x.kind.value == "rush_order"}
    a = {o.id: o for o in with_x.orders if o.id not in rush}
    b = {o.id: o for o in without.orders if o.id not in rush}
    assert a == b
