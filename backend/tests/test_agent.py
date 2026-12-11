import json
from typing import Any

import pytest
from fake_llm import FakeClient, text, tool

from twin.agent.actions import ActionStore
from twin.agent.loop import Conversation, Dispatcher
from twin.agent.tools import TOOLS, ToolContext, call_tool
from twin.live import LiveTower

KNOWN_S = 5.5 * 3600


@pytest.fixture()
def ctx() -> ToolContext:
    return ToolContext(live=LiveTower(seed=15, start_s=KNOWN_S), actions=ActionStore())


def _last_tool_output(messages: list[dict[str, Any]]) -> dict[str, Any]:
    for m in reversed(messages):
        if m["role"] == "user" and isinstance(m["content"], list):
            return json.loads(m["content"][-1]["content"])
    raise AssertionError("no tool result")


def test_tool_schemas_are_valid_json_schema() -> None:
    names = [t.schema()["name"] for t in TOOLS]
    assert len(names) == len(set(names))
    assert "approve_action" not in names  # the agent can never approve
    for t in TOOLS:
        s = t.schema()["input_schema"]
        assert s["type"] == "object"


def test_late_truck_flow_proposes_but_cannot_apply(ctx: ToolContext) -> None:
    options = {
        "options": [
            {
                "label": "spare truck",
                "changes": [{"kind": "spare_truck", "target": "OUT-1-BB-1", "value": 60}],
            },
            {"label": "dock solver", "changes": [{"kind": "dock_policy", "option": "cpsat"}]},
        ]
    }

    def answer(messages: list[dict[str, Any]]) -> Any:
        aid = ctx.actions.all()[0].id
        return text(f"Proposed {aid}; a person has to approve it in the UI.")

    def propose(messages: list[dict[str, Any]]) -> Any:
        out = _last_tool_output(messages)
        spare = next(s for s in out["scenarios"] if s["label"] == "spare truck")
        base = out["baseline_scenario_id"]
        late = out["scenarios"][0]["kpis"]["orders_late"]["value"]
        msg = tool(
            "propose_action",
            {
                "scenario_id": spare["scenario_id"],
                "rationale": f"{late:g} late orders vs 0 ({base})",
            },
            3,
        )
        return msg

    client = FakeClient(
        [
            tool("list_disruptions", {}, 1),
            tool("run_scenarios", options, 2),
            propose,
            lambda m: tool("apply_action", {"action_id": _last_tool_output(m)["action_id"]}, 4),
            answer,
        ]
    )
    conv = Conversation(ctx)
    events = list(Dispatcher(client, "claude-opus-5-5", "medium").ask(conv, "Truck to BB is late"))
    final = events[-1]
    assert final["type"] == "final" and final["verified"], final
    results = [e for e in events if e["type"] == "tool_result"]
    assert [r["name"] for r in results] == [
        "list_disruptions",
        "run_scenarios",
        "propose_action",
        "apply_action",
    ]
    assert results[3]["is_error"] and "pending" in results[3]["output"]["error"]
    action = ctx.actions.all()[0]
    assert action.status == "pending"
    assert ctx.live.spec.changes == ()  # nothing reached the live day
    # every model call carries effort and no temperature
    assert all(
        c["output_config"] == {"effort": "medium"} and "temperature" not in c for c in client.calls
    )
    assert final["cost_usd"] > 0


def test_approval_then_apply_changes_the_live_day(ctx: ToolContext) -> None:
    out, err = call_tool(
        ctx,
        "run_scenarios",
        {
            "options": [
                {
                    "label": "spare",
                    "changes": [{"kind": "spare_truck", "target": "OUT-1-BB-1", "value": 60}],
                }
            ]
        },
    )
    assert not err
    sid = out["scenarios"][1]["scenario_id"]
    prop, err = call_tool(ctx, "propose_action", {"scenario_id": sid, "rationale": "x"})
    assert not err
    aid = prop["action_id"]
    with pytest.raises(PermissionError):
        ctx.actions.apply(aid, ctx.live)
    ctx.actions.approve(aid)  # what POST /api/actions/{id}/approve does
    applied, err = call_tool(ctx, "apply_action", {"action_id": aid})
    assert not err and applied["status"] == "applied"
    assert [c.kind.value for c in ctx.live.spec.changes] == ["spare_truck"]
    # The live day now has exactly the approved scenario's changes. The scenario was a
    # forecast without the disruptions nobody knew about yet; the live day still has them.
    approved = ctx.scenarios[sid].spec
    assert ctx.live.spec == approved.model_copy(update={"known_at": None})
    assert ctx.live.forecast().id == sid


def test_invented_number_triggers_one_repair(ctx: ToolContext) -> None:
    client = FakeClient(
        [
            tool("get_kpis", {}, 1),
            text("On-time is 87.3 %."),  # not in any tool result
            text("I cannot give that number."),
        ]
    )
    conv = Conversation(ctx)
    events = list(Dispatcher(client, "claude-opus-5-5").ask(conv, "How are we doing?"))
    assert any(e["type"] == "repair" for e in events)
    assert events[-1]["verified"] is True
    assert events[-1]["answer"] == "I cannot give that number."


def test_answer_stays_unverified_after_failed_repair(ctx: ToolContext) -> None:
    client = FakeClient([text("We save 1234 km."), text("We save 1234 km.")])
    events = list(Dispatcher(client, "claude-opus-5-5").ask(Conversation(ctx), "Savings?"))
    assert events[-1]["verified"] is False and events[-1]["unsupported"] == ["1234"]


def test_bad_tool_input_is_returned_as_error(ctx: ToolContext) -> None:
    out, err = call_tool(ctx, "run_scenarios", {"options": []})
    assert err and out["error"] == "invalid input"
    out, err = call_tool(ctx, "propose_action", {"scenario_id": "S-00000000", "rationale": "x"})
    assert err
