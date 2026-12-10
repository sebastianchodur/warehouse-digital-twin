"""Reproduces the benchmark table in the README.

Protocol
  For each seed 1..10: order history = days 1..5, evaluation = day 6 (held out).
  Disruptions are off, so differences come from the policies only. Every policy
  runs on the same day with the same random streams (common random numbers).
  Slotting is learned from the history only; the move list is applied before
  the shift starts.

Usage (from the repository root):
  cd backend && uv run python ../benchmarks/run_all.py [--seeds 10] [--workers 4]

Writes benchmarks/results.json and the table between the bench markers in README.md.
"""

import argparse
import json
import statistics
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any

from twin.datagen import DemandConfig, make_dataset
from twin.datagen.deliveries import make_deliveries
from twin.layout import load_layout
from twin.network import load_network
from twin.opt.routing import batch_orders, tsp
from twin.opt.slotting import apply_plan, optimize_slotting
from twin.opt.tours import booking_order, nearest_neighbour, plan_tours
from twin.sim.hub import run_hub
from twin.sim.tower import run_day

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "config" / "warehouse.yaml"
NETWORK = ROOT / "config" / "network.yaml"
MATRIX = ROOT / "data" / "road_matrix.json"
TOUR_METHODS = [
    ("booking", "Booking order, trucks filled one after another"),
    ("nearest", "Nearest neighbour"),
    ("solver", "OR-Tools routing with time windows"),
]
HISTORY_DAYS, TEST_DAY, MAX_MOVES = 5, 6, 300
METRICS = ("avg_pick_travel_m", "picker_travel_km", "picker_util_pct", "on_time_pct")

POLICIES = [
    ("baseline", "As-received slotting, S-shape route, one tour per order"),
    ("route", "Route solver (OR-Tools) per order"),
    ("batch", "Order batching, S-shape route"),
    ("batch_route", "Order batching + route solver"),
    ("slot300", f"Slotting, at most {MAX_MOVES} moves"),
    ("slot300_aff", f"Slotting with affinity, at most {MAX_MOVES} moves"),
    ("slot_all", "Slotting without a move limit"),
    ("all300", f"Slotting ({MAX_MOVES} moves) + batching + route solver"),
]


def run_seed(seed: int) -> dict[str, Any]:
    layout = load_layout(CONFIG)
    cfg = DemandConfig(disruptions=False)
    history = [
        o
        for d in range(1, HISTORY_DAYS + 1)
        for o in make_dataset(seed, layout, day=d, cfg=cfg).orders
    ]
    day = make_dataset(seed, layout, day=TEST_DAY, cfg=cfg)
    out: dict[str, Any] = {
        "seed": seed,
        "orders": len(day.orders),
        "lines": sum(len(o.lines) for o in day.orders),
    }

    def slotted(max_moves: int | None, affinity: float) -> tuple[Any, dict[str, Any]]:
        t0 = time.perf_counter()
        plan = optimize_slotting(
            layout,
            day.products,
            day.initial_hus,
            history,
            HISTORY_DAYS,
            max_moves=max_moves,
            affinity_weight=affinity,
        )
        info = {
            "moves": len(plan.moves),
            "move_travel_km": plan.move_travel_m / 1000,
            "expected_reduction_pct": plan.expected_reduction_pct,
            "solve_s": time.perf_counter() - t0,
        }
        return day.model_copy(update={"initial_hus": apply_plan(day.initial_hus, plan)}), info

    s300, info300 = slotted(MAX_MOVES, 0.0)
    s300a, info300a = slotted(MAX_MOVES, 1.0)
    sall, infoall = slotted(None, 0.0)
    runs = {
        "baseline": (day, {}),
        "route": (day, {"sequencer": tsp}),
        "batch": (day, {"batcher": batch_orders}),
        "batch_route": (day, {"batcher": batch_orders, "sequencer": tsp}),
        "slot300": (s300, {}),
        "slot300_aff": (s300a, {}),
        "slot_all": (sall, {}),
        "all300": (s300, {"batcher": batch_orders, "sequencer": tsp}),
    }
    out["slotting"] = {"slot300": info300, "slot300_aff": info300a, "slot_all": infoall}
    for name, (data, kw) in runs.items():
        t0 = time.perf_counter()
        r = run_hub(layout, data, **kw)
        assert not r.violations, (seed, name, r.violations)
        out[name] = {m: r.final[m] for m in METRICS} | {"sim_s": time.perf_counter() - t0}
    return out


def _nearest(stops, trucks, **kw):  # type: ignore[no-untyped-def]
    return nearest_neighbour(stops, trucks, distance=kw["distance"])


def run_tours(seed: int) -> dict[str, Any]:
    """Delivery tours of all five depots for one day, driven in the simulation."""
    layout = load_layout(CONFIG)
    network = load_network(NETWORK, MATRIX)
    cfg = DemandConfig(disruptions=False)
    day = make_dataset(seed, layout, day=TEST_DAY, cfg=cfg)
    deliveries = make_deliveries(seed, TEST_DAY, network, cfg)
    out: dict[str, Any] = {
        "seed": seed,
        "stops": len(deliveries),
        "pallets": sum(s.pallets for s in deliveries),
    }
    planners = {"booking": booking_order, "nearest": _nearest, "solver": plan_tours}
    keys = ("delivery_km", "delivery_trucks", "delivery_on_time_pct", "delivery_late_min")
    for name, planner in planners.items():
        r = run_day(layout, network, day, deliveries, planner=planner).network
        unassigned = sum(len(p.unassigned) for p in r.plans.values())
        out[name] = {k: r.final[k] for k in keys} | {"unassigned": unassigned}
    return out


def tour_table(results: list[dict[str, Any]]) -> str:
    stops = statistics.mean(r["stops"] for r in results)
    pallets = statistics.mean(r["pallets"] for r in results)
    lines = [
        f"Delivery tours of all five depots for one day, driven in the simulation with random "
        f"travel variation, {len(results)} seeds. About {stops:.0f} customer stops and "
        f"{pallets:.0f} pallets a day; 4 trucks of 18 pallets per depot.",
        "",
        "| Method | Kilometres a day | Change vs booking order (range) | Trucks used "
        "| On-time stops | Late minutes |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for name, label in TOUR_METHODS:
        km = statistics.mean(r[name]["delivery_km"] for r in results)
        chg = [100 * (r[name]["delivery_km"] / r["booking"]["delivery_km"] - 1) for r in results]
        change = (
            "-"
            if name == "booking"
            else f"{statistics.mean(chg):+.1f} % ({min(chg):+.1f} to {max(chg):+.1f})"
        )
        trucks = statistics.mean(r[name]["delivery_trucks"] for r in results)
        on_time = statistics.mean(r[name]["delivery_on_time_pct"] for r in results)
        late = statistics.mean(r[name]["delivery_late_min"] for r in results)
        lines.append(
            f"| {label} | {km:,.0f} | {change} | {trucks:.1f} | {on_time:.1f} % | {late:.0f} |"
        )
    missing = {label: sum(r[n]["unassigned"] for r in results) for n, label in TOUR_METHODS}
    if any(missing.values()):
        parts = [f"{label.split(',')[0]}: {n}" for label, n in missing.items() if n]
        lines += [
            "",
            f"Stops that did not fit on any truck over all {len(results)} days ("
            + "; ".join(parts)
            + "). Those stops are not driven, so their kilometres and lateness are missing "
            "from that row.",
        ]
    return "\n".join(lines)


def _replace(text: str, name: str, md: str) -> str:
    start, end = f"<!-- {name}:start -->", f"<!-- {name}:end -->"
    if start not in text or end not in text:
        return text
    head, rest = text.split(start, 1)
    return head + start + "\n" + md + "\n" + end + rest.split(end, 1)[1]


def summarize(results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows = []
    for name, label in POLICIES:
        red = [
            100 * (1 - r[name]["avg_pick_travel_m"] / r["baseline"]["avg_pick_travel_m"])
            for r in results
        ]
        util = [r[name]["picker_util_pct"] for r in results]
        ontime = [r[name]["on_time_pct"] for r in results]
        moves = (
            [r["slotting"][name]["moves"] for r in results]
            if name in results[0]["slotting"]
            else None
        )
        rows.append(
            {
                "policy": name,
                "label": label,
                "m_per_line": statistics.mean(r[name]["avg_pick_travel_m"] for r in results),
                "reduction_mean": statistics.mean(red),
                "reduction_min": min(red),
                "reduction_max": max(red),
                "picker_util": statistics.mean(util),
                "on_time": statistics.mean(ontime),
                "moves": statistics.mean(moves) if moves else 0,
            }
        )
    return rows


def table(rows: list[dict[str, Any]], seeds: int) -> str:
    lines = [
        f"Measured in simulation on a held-out day, {seeds} seeds, no disruptions. "
        "Travel is metres walked per picked order line; "
        "the change is against the baseline on the same seed.",
        "",
        "| Policy | Travel per line | Change, mean | Change, worst seed | Change, best seed "
        "| Picker utilization | On-time orders |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for r in rows:
        if r["policy"] == "baseline":
            change = worst = best = "-"
        else:
            change = f"{-r['reduction_mean']:+.1f} %"
            worst = f"{-r['reduction_min']:+.1f} %"
            best = f"{-r['reduction_max']:+.1f} %"
        lines.append(
            f"| {r['label']} | {r['m_per_line']:.1f} m | {change} | {worst} | {best} "
            f"| {r['picker_util']:.1f} % | {r['on_time']:.1f} % |"
        )
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", type=int, default=10)
    ap.add_argument("--workers", type=int, default=4)
    args = ap.parse_args()
    t0 = time.perf_counter()
    with ProcessPoolExecutor(args.workers) as pool:
        results = sorted(pool.map(run_seed, range(1, args.seeds + 1)), key=lambda r: r["seed"])
        tours = sorted(pool.map(run_tours, range(1, args.seeds + 1)), key=lambda r: r["seed"])
    rows = summarize(results)
    (ROOT / "benchmarks" / "results.json").write_text(
        json.dumps(
            {
                "protocol": {
                    "history_days": HISTORY_DAYS,
                    "test_day": TEST_DAY,
                    "max_moves": MAX_MOVES,
                    "seeds": args.seeds,
                },
                "summary": rows,
                "per_seed": results,
                "tours_per_seed": tours,
            },
            indent=1,
        )
    )
    md, md_tours = table(rows, args.seeds), tour_table(tours)
    readme = ROOT / "README.md"
    readme.write_text(_replace(_replace(readme.read_text(), "bench", md), "tours", md_tours))
    print(md)
    print()
    print(md_tours)
    print(f"\n{args.seeds} seeds in {time.perf_counter() - t0:.0f} s")


if __name__ == "__main__":
    main()
