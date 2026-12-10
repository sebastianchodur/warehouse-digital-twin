"""Command line entry point: `uv run twin --help`."""

import argparse
import time
from pathlib import Path

from twin.datagen import DemandConfig, make_dataset
from twin.layout import load_layout
from twin.sim.hub import run_hub

ROOT = Path(__file__).resolve().parents[3]
DEFAULT_CONFIG = ROOT / "config" / "warehouse.yaml"


def _fmt(v: float | None) -> str:
    return "n/a" if v is None else f"{v:,.1f}"


def cmd_simulate(args: argparse.Namespace) -> None:
    layout = load_layout(args.config)
    data = make_dataset(
        args.seed, layout, day=args.day, cfg=DemandConfig(disruptions=not args.no_disruptions)
    )
    t0 = time.perf_counter()
    result = run_hub(layout, data)
    wall_ms = (time.perf_counter() - t0) * 1000
    print(f"Hub day: seed {args.seed}, day {args.day}, simulated in {wall_ms:.0f} ms")
    for d in data.disruptions:
        print(
            f"  disruption {d.kind.value} at {6 + d.at_s / 3600:.2f} h, "
            f"target {d.target_id} {d.note}"
        )
    for k, v in result.final.items():
        print(f"  {k:<20} {_fmt(v)}")
    if result.violations:
        print("  INVARIANT VIOLATIONS:", *result.violations, sep="\n    ")
    if args.save:
        from twin.db import engine
        from twin.db.store import save_run

        rid = save_run(engine(), layout, result, wall_ms=wall_ms, label=args.label)
        print(f"Saved as sim_run {rid}")


def cmd_tower(args: argparse.Namespace) -> None:
    from twin.datagen.deliveries import make_deliveries
    from twin.network import load_network
    from twin.sim.tower import run_day

    layout = load_layout(args.config)
    network = load_network(ROOT / "config" / "network.yaml", ROOT / "data" / "road_matrix.json")
    cfg = DemandConfig(disruptions=not args.no_disruptions)
    data = make_dataset(args.seed, layout, day=args.day, cfg=cfg)
    t0 = time.perf_counter()
    r = run_day(layout, network, data, make_deliveries(args.seed, args.day, network, cfg))
    print(
        f"Control tower day: seed {args.seed}, simulated in {(time.perf_counter() - t0) * 1000:.0f} ms"
    )
    print("Hub")
    for k in ("orders", "on_time_pct", "avg_pick_travel_m", "dock_wait_min"):
        print(f"  {k:<22} {_fmt(r.hub.final[k])}")
    print("Network")
    for k, v in r.network.final.items():
        print(f"  {k:<22} {_fmt(v)}")
    for run in r.network.runs:
        late = run.delay_s or 0
        print(
            f"  {run.vehicle:<14} {run.appt.id:<16} {late / 60:5.0f} min late at {run.appt.site_id}"
        )


def cmd_load_master(args: argparse.Namespace) -> None:
    from twin.db import engine
    from twin.db.store import load_master

    layout = load_layout(args.config)
    data = make_dataset(args.seed, layout)
    load_master(engine(), layout, data)
    print(
        f"Loaded {len(layout.bins)} storage bins, {len(layout.doors)} dock doors, "
        f"{len(data.products)} products"
    )


def main() -> None:
    p = argparse.ArgumentParser(prog="twin")
    p.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    sub = p.add_subparsers(required=True)
    s = sub.add_parser("simulate", help="simulate one hub day")
    s.add_argument("--seed", type=int, default=1)
    s.add_argument("--day", type=int, default=1)
    s.add_argument("--no-disruptions", action="store_true")
    s.add_argument("--save", action="store_true", help="store the run and KPIs in Postgres")
    s.add_argument("--label", default="")
    s.set_defaults(func=cmd_simulate)
    tw = sub.add_parser("tower", help="simulate one day of the hub and the network")
    tw.add_argument("--seed", type=int, default=1)
    tw.add_argument("--day", type=int, default=1)
    tw.add_argument("--no-disruptions", action="store_true")
    tw.set_defaults(func=cmd_tower)
    m = sub.add_parser(
        "load-master", help="load layout, resources and product catalog into Postgres"
    )
    m.add_argument("--seed", type=int, default=1)
    m.set_defaults(func=cmd_load_master)
    args = p.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
