import json
from typing import Any

from fake_llm import FakeClient, text, tool
from fastapi.testclient import TestClient

from twin.agent.loop import Dispatcher
from twin.api import create_app

SPARE = {
    "options": [
        {
            "label": "spare truck",
            "changes": [{"kind": "spare_truck", "target": "OUT-1-BB-1", "value": 60}],
        }
    ]
}


def _client() -> tuple[TestClient, Any]:
    app = create_app(15, run_clock=False)
    return TestClient(app), app.state.tower


def _events(body: str) -> list[dict[str, Any]]:
    return [json.loads(line[6:]) for line in body.splitlines() if line.startswith("data: ")]


def test_static_and_live_endpoints() -> None:
    c, _ = _client()
    assert len(c.get("/api/layout").json()["bins"]) == 2016
    net = c.get("/api/network").json()
    assert net["hub"] == "ZA" and "ZA>BA" in net["roads"]
    s = c.get("/api/state").json()
    assert s["time"] == "06:00" and s["kpis"]["as_of"] == "06:00"
    r = c.post("/api/time", json={"jump": "next_disruption"}).json()
    assert r["time"] != "06:00"
    assert c.post("/api/time", json={"speed": 7}).status_code == 422


def test_chat_proposes_and_only_the_ui_approves() -> None:
    c, tower = _client()
    tower.live.jump_to(5.5 * 3600)

    def propose(messages: list[dict[str, Any]]) -> Any:
        out = json.loads(messages[-1]["content"][-1]["content"])
        sid = next(s["scenario_id"] for s in out["scenarios"] if s["label"] == "spare truck")
        return tool("propose_action", {"scenario_id": sid, "rationale": "spare truck"}, 2)

    tower.dispatcher = Dispatcher(
        FakeClient(
            [
                tool("run_scenarios", SPARE, 1),
                propose,
                lambda m: text("I propose the spare truck; please approve it in the interface."),
            ]
        )
    )
    events = _events(c.post("/api/chat", json={"message": "BB truck is late"}).text)
    assert events[0]["type"] == "conversation" and events[-1]["type"] == "final"
    assert events[-1]["verified"]
    actions = c.get("/api/actions").json()
    assert len(actions) == 1 and actions[0]["status"] == "pending"
    before = c.get("/api/state").json()["kpis"]
    assert tower.live.spec.changes == ()

    aid = actions[0]["id"]
    approved = c.post(f"/api/actions/{aid}/approve").json()
    assert approved["status"] == "applied"
    assert [ch.kind.value for ch in tower.live.spec.changes] == ["spare_truck"]
    assert c.post(f"/api/actions/{aid}/approve").status_code == 409  # not twice
    after = c.get("/api/state").json()
    assert after["kpis"]["as_of"] == before["as_of"]
    trace = c.get(f"/api/conversations/{events[0]['id']}/trace").json()
    assert [t["kind"] for t in trace].count("model") == 3


def test_rejected_action_is_never_applied() -> None:
    c, tower = _client()
    tower.live.jump_to(5.5 * 3600)
    tower.dispatcher = Dispatcher(
        FakeClient(
            [
                tool("run_scenarios", SPARE, 1),
                lambda m: tool(
                    "propose_action",
                    {
                        "scenario_id": json.loads(m[-1]["content"][-1]["content"])["scenarios"][1][
                            "scenario_id"
                        ],
                        "rationale": "x",
                    },
                    2,
                ),
                text("Proposed."),
            ]
        )
    )
    c.post("/api/chat", json={"message": "late truck"})
    aid = c.get("/api/actions").json()[0]["id"]
    assert c.post(f"/api/actions/{aid}/reject").json()["status"] == "rejected"
    assert c.post(f"/api/actions/{aid}/approve").status_code == 409
    assert tower.live.spec.changes == ()


def test_inject_disruption() -> None:
    c, tower = _client()
    r = c.post("/api/disruptions", json={"kind": "forklift_breakdown", "value": 30})
    assert r.status_code == 200
    assert tower.live.spec.changes[0].kind.value == "forklift_breakdown"
    bad = c.post("/api/disruptions", json={"kind": "delay_truck", "target": "NOPE", "value": 30})
    assert bad.status_code == 409
