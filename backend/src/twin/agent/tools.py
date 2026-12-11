"""Tools the dispatcher agent can call.

Every tool has a Pydantic input model; its JSON schema is generated from the
model. Tools compute every number the agent may use, round it, and tag it with
the scenario id it belongs to. There is deliberately no tool to approve an
action: only the UI endpoint can do that.
"""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError

from twin.agent.actions import ActionStore
from twin.datagen import DemandConfig, make_dataset
from twin.live import LiveTower, clock
from twin.opt.slotting import optimize_slotting
from twin.opt.tours import booking_order, evaluate
from twin.scenarios import KPIS, ScenarioResult, compare, run_many, score, static
from twin.sim.changes import Change, ChangeKind


@dataclass
class ToolContext:
    live: LiveTower
    actions: ActionStore
    scenarios: dict[str, ScenarioResult] = field(default_factory=dict)
    issued_ids: set[str] = field(default_factory=set)  # ids this conversation has seen


# ------------------------------------------------------------------ inputs
class NoInput(BaseModel):
    pass


class ChangeIn(BaseModel):
    kind: ChangeKind = Field(
        description=(
            "Actions: spare_truck (target = outbound appointment id, value = minutes until the "
            "spare truck arrives, at least 45), dock_policy (option fifo or cpsat), pick_policy "
            "(option single, batch or batch_route), extra_forklift (value = how many), "
            "replan_tours (only before 07:00). Hypothetical disruptions: delay_truck (target = "
            "appointment id, value = minutes), road_delay (target 'A>B', value = time factor), "
            "forklift_breakdown (value = minutes)."
        )
    )
    target: str = ""
    value: float = 0.0
    option: str = ""


class ScenarioOption(BaseModel):
    label: str = Field(description="Short name, e.g. 'spare truck'")
    changes: list[ChangeIn] = Field(min_length=1, max_length=4)


class RunScenariosIn(BaseModel):
    options: list[ScenarioOption] = Field(
        min_length=1,
        max_length=6,
        description="Options to compare. 'Do nothing' is always added as the baseline.",
    )


class CompareIn(BaseModel):
    scenario_ids: list[str] = Field(min_length=2, max_length=7)
    baseline_id: str


class ScenarioIdIn(BaseModel):
    scenario_id: str


class SlottingIn(BaseModel):
    max_moves: int = Field(300, ge=10, le=2000, description="Most handling units to move tonight")


class ToursIn(BaseModel):
    depot: Literal["BA", "KE", "BB", "BRNO", "OSTRAVA"] | None = None


class ProposeIn(BaseModel):
    scenario_id: str
    rationale: str = Field(max_length=600)


class ActionIdIn(BaseModel):
    action_id: str


# ------------------------------------------------------------------- helpers
def _r(x: float | None, nd: int = 1) -> float | None:
    return None if x is None else round(x, nd)


def _kpis(r: ScenarioResult) -> dict[str, Any]:
    out = {}
    for key, (label, unit, _) in KPIS.items():
        v = r.kpis.get(key)
        out[key] = {
            "label": label,
            "unit": unit,
            "value": _r(v, 0 if unit in ("orders", "trucks") else 1),
        }
    return out


def _truck_rows(r: ScenarioResult) -> dict[str, dict[str, Any]]:
    return {
        t.id: {
            "site": t.site,
            "arrived": clock(t.arrived_s),
            "planned_departure": clock(t.planned_departure_s),
            "departed": clock(t.departed_s),
            "orders": t.orders,
            "late_orders": t.late_orders,
        }
        for t in r.trucks
        if t.direction == "outbound"
    }


# --------------------------------------------------------------------- tools
def get_kpis(ctx: ToolContext, _: NoInput) -> dict[str, Any]:
    with ctx.live.lock:
        return {"scenario_id": ctx.live.spec.id, **ctx.live.kpis()}


def get_state_summary(ctx: ToolContext, _: NoInput) -> dict[str, Any]:
    with ctx.live.lock:
        return ctx.live.summary()


def list_disruptions(ctx: ToolContext, _: NoInput) -> dict[str, Any]:
    with ctx.live.lock:
        items = ctx.live.known_disruptions()
        return {
            "scenario_id": ctx.live.spec.id,
            "time": clock(ctx.live.now),
            "count": len(items),
            "disruptions": items,
        }


def run_scenarios(ctx: ToolContext, inp: RunScenariosIn) -> dict[str, Any]:
    with ctx.live.lock:
        fork_s = ctx.live.now
        base = ctx.live.fork()
        specs = [base]
        labels = {base.id: "do nothing"}
        for opt in inp.options:
            changes = [
                Change(kind=c.kind, at_s=fork_s, target=c.target, value=c.value, option=c.option)
                for c in opt.changes
            ]
            spec = ctx.live.fork(*changes)
            specs.append(spec)
            labels.setdefault(spec.id, opt.label)
    t0 = time.perf_counter()
    results = run_many(specs)
    for r in results:
        ctx.scenarios[r.id] = r
    baseline = results[0]
    table = compare(results, baseline.id)
    base_trucks = _truck_rows(baseline)
    ranked = sorted(results, key=score)
    out_scenarios = []
    for r in results:
        trucks = _truck_rows(r)
        changed = {k: v for k, v in trucks.items() if v != base_trucks.get(k)}
        diffs = {
            row["kpi"]: row["values"][r.id]
            for row in table["rows"]
            if r.id != baseline.id and row["values"][r.id].get("diff") not in (None, 0, 0.0)
        }
        out_scenarios.append(
            {
                "scenario_id": r.id,
                "label": labels[r.id],
                "changes_applied": [
                    {"change": d, "outcome": o}
                    for d, o in r.applied
                    if not any(d == c.describe() for c in ctx.live.spec.changes)
                ],
                "kpis": _kpis(r),
                "differences_vs_do_nothing": diffs,
                "outbound_trucks_that_differ": changed,
            }
        )
    late = {k: v for k, v in base_trucks.items() if v["late_orders"]}
    return {
        "fork_time": clock(fork_s),
        "baseline_scenario_id": baseline.id,
        "do_nothing_late_trucks": late,
        "scenarios": out_scenarios,
        "ranking": [
            {"rank": i + 1, "scenario_id": r.id, "label": labels[r.id]}
            for i, r in enumerate(ranked)
        ],
        "ranking_rule": "fewest late hub orders, then fewest late minutes at customers, "
        "then fewest spare trucks, then fewest kilometres",
        "simulation_seconds": round(time.perf_counter() - t0, 1),
    }


def compare_scenarios(ctx: ToolContext, inp: CompareIn) -> dict[str, Any]:
    missing = [i for i in [*inp.scenario_ids, inp.baseline_id] if i not in ctx.scenarios]
    if missing:
        raise ValueError(f"unknown scenario ids {missing}; run them with run_scenarios first")
    ids = list(dict.fromkeys([inp.baseline_id, *inp.scenario_ids]))
    return compare([ctx.scenarios[i] for i in ids], inp.baseline_id)


def get_scenario(ctx: ToolContext, inp: ScenarioIdIn) -> dict[str, Any]:
    r = ctx.scenarios.get(inp.scenario_id)
    if r is None:
        raise ValueError(f"unknown scenario {inp.scenario_id}")
    return {
        "scenario_id": r.id,
        "changes": [{"at": clock(c.at_s), "change": c.describe()} for c in r.spec.changes],
        "kpis": _kpis(r),
        "outbound_trucks": _truck_rows(r),
    }


def optimize_slotting_tool(ctx: ToolContext, inp: SlottingIn) -> dict[str, Any]:
    layout, _ = static()
    seed, day = ctx.live.spec.seed, ctx.live.spec.day
    cfg = DemandConfig(disruptions=False)
    history_days = list(range(day - 5, day))
    history = [o for d in history_days for o in make_dataset(seed, layout, day=d, cfg=cfg).orders]
    today = make_dataset(seed, layout, day=day, cfg=cfg)
    plan = optimize_slotting(
        layout,
        today.products,
        today.initial_hus,
        history,
        len(history_days),
        max_moves=inp.max_moves,
    )
    pid = "SL-" + hashlib.sha1(f"{seed}-{day}-{inp.max_moves}".encode()).hexdigest()[:8]
    return {
        "plan_id": pid,
        "based_on": f"orders of the {len(history_days)} previous days",
        "moves": len(plan.moves),
        "move_travel_km": _r(plan.move_travel_m / 1000),
        "expected_m_per_line_before": _r(plan.expected_m_per_line_before),
        "expected_m_per_line_after": _r(plan.expected_m_per_line_after),
        "expected_reduction_pct": _r(plan.expected_reduction_pct),
        "note": "A model estimate, not a simulation. Moves are done overnight; in the benchmark "
        "the simulation measured about 34 % less travel where this model expected 40 %.",
        "first_moves": [
            {"handling_unit": m.hu_id, "from": m.from_bin, "to": m.to_bin} for m in plan.moves[:5]
        ],
    }


def plan_tours_tool(ctx: ToolContext, inp: ToursIn) -> dict[str, Any]:
    with ctx.live.lock:
        net = ctx.live.sim.net
        depots = [inp.depot] if inp.depot else list(net.plans)
        f = net.net.fleet
        out = {}
        for depot in depots:
            stops = [s for s in net.deliveries if s.depot == depot]
            trucks = net.trucks[depot]
            args = (
                stops,
                trucks,
                net.duration,
                net.net.distance,
                f.service_s_per_stop,
                f.service_s_per_pallet,
            )
            plan = evaluate(net.plans[depot], *args)
            base = evaluate(booking_order(stops, trucks), *args)
            out[depot] = {
                "stops": plan.stops,
                "trucks_used": plan.trucks_used,
                "planned_km": _r(plan.km),
                "planned_late_stops": plan.late_stops,
                "booking_order_km": _r(base.km),
                "booking_order_late_stops": base.late_stops,
                "km_saved_vs_booking_order": _r(base.km - plan.km),
            }
        return {"scenario_id": ctx.live.spec.id, "tours_started": net.tours_started, "depots": out}


def propose_action(ctx: ToolContext, inp: ProposeIn) -> dict[str, Any]:
    r = ctx.scenarios.get(inp.scenario_id)
    if r is None:
        raise ValueError("propose only a scenario you ran in this conversation")
    live_changes = ctx.live.spec.changes
    if r.spec.changes[: len(live_changes)] != live_changes or r.spec.seed != ctx.live.spec.seed:
        raise ValueError("the live day has changed since this scenario was run; run it again")
    actions = [c for c in r.spec.changes[len(live_changes) :] if c.is_action]
    if not actions:
        raise ValueError("this scenario contains no dispatcher action")
    baseline = ctx.scenarios.get(ctx.live.spec.id) or next(
        (s for s in ctx.scenarios.values() if s.spec == ctx.live.fork()), None
    )
    action = ctx.actions.propose(
        scenario_id=r.id,
        changes=actions,
        rationale=inp.rationale,
        before=baseline.kpis if baseline else {},
        after=r.kpis,
    )
    return {
        "action_id": action.id,
        "scenario_id": action.scenario_id,
        "status": action.status,
        "changes": [c.describe() for c in actions],
        "note": "Waiting for a person to approve it in the UI. You cannot approve it.",
    }


def apply_action(ctx: ToolContext, inp: ActionIdIn) -> dict[str, Any]:
    a = ctx.actions.get(inp.action_id)
    if a is None:
        raise ValueError(f"unknown action {inp.action_id}")
    if a.status == "applied":
        return {"action_id": a.id, "status": a.status, "note": "already applied"}
    if a.status != "approved":
        raise PermissionError(
            f"action {a.id} is {a.status}; only an approved action can be applied"
        )
    ctx.actions.apply(a.id, ctx.live)
    return {"action_id": a.id, "status": ctx.actions.get(a.id).status}  # type: ignore[union-attr]


# ------------------------------------------------------------------ registry
@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    input_model: type[BaseModel]
    fn: Callable[[ToolContext, Any], dict[str, Any]]

    def schema(self) -> dict[str, Any]:
        s = self.input_model.model_json_schema()
        s.pop("title", None)
        return {"name": self.name, "description": self.description, "input_schema": s}


TOOLS = [
    Tool("get_kpis", "Current KPIs of the live day (hub and network).", NoInput, get_kpis),
    Tool(
        "get_state_summary",
        "Live state: time, trucks not yet departed with their expected "
        "arrival and status, resources, vehicles on the road, changes already applied.",
        NoInput,
        get_state_summary,
    ),
    Tool(
        "list_disruptions",
        "Disruptions known so far today, with delays and affected trucks.",
        NoInput,
        list_disruptions,
    ),
    Tool(
        "run_scenarios",
        "Fork the live day at the current time and simulate the rest of the "
        "day for each option and for doing nothing. Returns KPIs, differences against doing "
        "nothing (already computed), the outbound trucks whose outcome changes and a ranking. "
        "Use this for every what-if question.",
        RunScenariosIn,
        run_scenarios,
    ),
    Tool(
        "compare_scenarios",
        "Compare scenarios already run in this conversation against a "
        "baseline; differences and percentages are computed for you.",
        CompareIn,
        compare_scenarios,
    ),
    Tool(
        "get_scenario",
        "Details of one scenario run in this conversation.",
        ScenarioIdIn,
        get_scenario,
    ),
    Tool(
        "optimize_slotting",
        "Plan overnight re-slotting of fast movers from the previous "
        "days' orders. Returns the move list size and the model's expected travel reduction.",
        SlottingIn,
        optimize_slotting_tool,
    ),
    Tool(
        "plan_tours",
        "Today's delivery tour plan per depot compared with booking-order tours.",
        ToursIn,
        plan_tours_tool,
    ),
    Tool(
        "propose_action",
        "Store a recommended scenario as a pending action for a person to "
        "approve in the UI. Call it once you recommend something.",
        ProposeIn,
        propose_action,
    ),
    Tool(
        "apply_action",
        "Apply an action a person has already approved. Refuses anything not approved.",
        ActionIdIn,
        apply_action,
    ),
]
BY_NAME = {t.name: t for t in TOOLS}


def call_tool(ctx: ToolContext, name: str, raw: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """Run a tool. Returns (result, is_error); errors are returned to the model, not raised."""
    tool = BY_NAME.get(name)
    if tool is None:
        return {"error": f"unknown tool {name}"}, True
    try:
        inp = tool.input_model.model_validate(raw)
        result = tool.fn(ctx, inp)
    except ValidationError as exc:
        return {"error": "invalid input", "details": json.loads(exc.json())[:5]}, True
    except (ValueError, PermissionError, KeyError) as exc:
        return {"error": str(exc)}, True
    for key in ("scenario_id", "baseline_scenario_id", "plan_id", "action_id"):
        if isinstance(result.get(key), str):
            ctx.issued_ids.add(result[key])
    for s in result.get("scenarios", []):
        if isinstance(s, dict) and isinstance(s.get("scenario_id"), str):
            ctx.issued_ids.add(s["scenario_id"])
    return result, False
