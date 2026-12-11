"""Command line entry point: `uv run twin --help`."""

import argparse
import json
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
    ms = (time.perf_counter() - t0) * 1000
    print(f"Control tower day: seed {args.seed}, simulated in {ms:.0f} ms")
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


def cmd_eval_run(args: argparse.Namespace) -> None:
    import os

    from twin.agent.loop import Dispatcher
    from twin.api import load_env
    from twin.evals import load_cases, run_case, save, score, summary

    load_env()
    if not os.environ.get("ANTHROPIC_API_KEY"):
        raise SystemExit("ANTHROPIC_API_KEY is not set (put it in .env); the eval calls the API.")
    import anthropic

    dispatcher = Dispatcher(anthropic.Anthropic(), args.model, args.effort)
    cases = [c for c in load_cases() if not args.case or c.id in args.case]
    results = []
    for case in cases:
        t = run_case(case, dispatcher)
        save(t)
        r = score(case, t)
        results.append(r)
        state = "pass" if r["passed"] else "FAIL " + ", ".join(r["failed"])
        print(f"{case.id:28} {state:40} ${r['cost_usd']:.3f} {r['seconds']} s", flush=True)
    print(json.dumps(summary(results), indent=1))


def cmd_eval_score(args: argparse.Namespace) -> None:
    from twin.evals import ROOT, TRANSCRIPTS, load_cases, score_folder, summary, table

    cases = load_cases()
    per_model = {}
    for folder in sorted(p for p in TRANSCRIPTS.glob("*") if p.is_dir()):
        results = score_folder(cases, folder)
        if results:
            per_model[folder.name] = summary(results)
            for r in results:
                if not r["passed"]:
                    print(f"{folder.name}: {r['case']} failed {', '.join(r['failed'])}")
    if not per_model:
        raise SystemExit("no transcripts yet; run `twin eval run` first")
    out = ROOT / "evals" / "results.json"
    out.write_text(json.dumps(per_model, indent=1) + "\n")
    md = table(per_model)
    readme = ROOT / "README.md"
    text = readme.read_text()
    start, end = "<!-- eval:start -->", "<!-- eval:end -->"
    if start in text and end in text:
        head, rest = text.split(start, 1)
        readme.write_text(head + start + "\n" + md + "\n" + end + rest.split(end, 1)[1])
    print(md)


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
    ev = sub.add_parser("eval", help="dispatcher eval suite").add_subparsers(required=True)
    er = ev.add_parser("run", help="run the cases against the API and save transcripts (paid)")
    er.add_argument("--model", default=None)
    er.add_argument("--effort", default=None)
    er.add_argument("--case", action="append", help="only these case ids")
    er.set_defaults(func=cmd_eval_run)
    es = ev.add_parser("score", help="score saved transcripts (free)")
    es.set_defaults(func=cmd_eval_score)
    args = p.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
