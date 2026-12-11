"""FastAPI app: live state over WebSocket, chat over server-sent events, approvals.

Run: uv run uvicorn twin.api:app --port 8000
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
from collections.abc import AsyncIterator, Iterator
from dataclasses import asdict
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from twin import views
from twin.agent.actions import Action, ActionStore
from twin.agent.loop import Conversation, Dispatcher, TraceEntry
from twin.agent.tools import ToolContext
from twin.live import DEMO_SEED, SPEEDS, LiveTower, clock
from twin.scenarios import static
from twin.sim.changes import Change, ChangeKind

log = logging.getLogger("twin.api")
ROOT = Path(__file__).resolve().parents[4]
TICK_S = 0.2


def load_env(path: Path = ROOT / ".env") -> None:
    """Read KEY=value lines into the environment without overriding existing variables."""
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            key, _, value = line.partition("=")
            if value.strip():
                os.environ.setdefault(key.strip(), value.strip())


class App:
    """Process-wide state: the live day, actions, conversations and the agent."""

    def __init__(self, seed: int = DEMO_SEED) -> None:
        self.live = LiveTower(seed=seed)
        self.actions = ActionStore()
        self.conversations: dict[str, Conversation] = {}
        self.dispatcher: Dispatcher | None = None
        self.db_ok = os.environ.get("TWIN_DB", "on") != "off"

    def agent(self) -> Dispatcher:
        if self.dispatcher is None:
            if not os.environ.get("ANTHROPIC_API_KEY"):
                raise HTTPException(503, "ANTHROPIC_API_KEY is not set; the dispatcher is off")
            import anthropic

            self.dispatcher = Dispatcher(anthropic.Anthropic(), sink=self.store_trace)
        return self.dispatcher

    # Postgres writes are best effort: the demo keeps running without a database.
    def _db(self, record: Any) -> None:
        if not self.db_ok:
            return
        try:
            from sqlalchemy.orm import Session

            from twin.db import engine

            with Session(engine()) as s:
                s.merge(record)
                s.commit()
        except Exception as exc:
            self.db_ok = False
            log.warning("database unavailable, continuing in memory: %s", exc)

    def store_trace(self, e: TraceEntry) -> None:
        from twin.db.models import AgentTrace

        self._db(
            AgentTrace(
                conversation=e.conversation,
                step=e.step,
                kind=e.kind,
                name=e.name,
                input=_jsonable(e.input),
                output=_jsonable(e.output),
                latency_ms=e.latency_ms,
                input_tokens=e.input_tokens,
                output_tokens=e.output_tokens,
                cache_read_tokens=e.cache_read_tokens,
                cache_write_tokens=e.cache_write_tokens,
                cost_usd=e.cost_usd,
            )
        )

    def store_action(self, a: Action) -> None:
        from twin.db.models import ActionRecord

        p = a.public()
        self._db(
            ActionRecord(
                id=a.id,
                scenario_id=a.scenario_id,
                changes=p["changes"],
                rationale=a.rationale,
                before=_jsonable(a.before),
                after=_jsonable(a.after),
                status=a.status,
            )
        )

    def conversation(self, cid: str | None) -> Conversation:
        if cid and cid in self.conversations:
            return self.conversations[cid]
        conv = Conversation(ToolContext(self.live, self.actions))
        self.conversations[conv.id] = conv
        return conv


def _jsonable(x: Any) -> Any:
    return json.loads(json.dumps(x, default=str))


# ------------------------------------------------------------------ requests
class TimeIn(BaseModel):
    playing: bool | None = None
    speed: int | None = Field(None, description=f"one of {SPEEDS}")
    jump: Literal["next_disruption", "start"] | None = None


class DisruptionIn(BaseModel):
    kind: Literal["delay_truck", "road_delay", "forklift_breakdown"]
    target: str = ""
    value: float = Field(gt=0)


class ChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    conversation_id: str | None = None


def create_app(seed: int = DEMO_SEED, *, run_clock: bool = True) -> FastAPI:
    load_env()
    state = App(seed)

    @contextlib.asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        task = asyncio.create_task(_clock()) if run_clock else None
        yield
        if task:
            task.cancel()

    async def _clock() -> None:
        while True:
            await asyncio.sleep(TICK_S)
            if state.live.playing:
                await asyncio.to_thread(state.live.advance, TICK_S * state.live.speed)
                if state.live.now >= state.live.end_s:
                    state.live.playing = False

    app = FastAPI(title="Logistics control tower", lifespan=lifespan)
    app.state.tower = state

    # ------------------------------------------------------------ static data
    @app.get("/api/network")
    def network() -> dict[str, Any]:
        _, net = static()
        live = state.live.sim.net
        tours = {
            depot: [
                [
                    depot,
                    *[next(s.node_id for s in live.deliveries if s.id == sid) for sid in seq],
                    depot,
                ]
                for seq in plan.tours.values()
                if seq
            ]
            for depot, plan in live.plans.items()
        }
        return {
            "source": net.source,
            "hub": net.hub,
            "nodes": [asdict(n) for n in net.nodes.values()],
            "roads": {k: v for k, v in net._shapes.items()},
            "tours": tours,
        }

    @app.get("/api/layout")
    def layout() -> dict[str, Any]:
        lay, _ = static()
        return {
            "width": lay.width,
            "length": lay.length,
            "aisle_x": lay.aisle_x,
            "bay_width": lay.bay_width,
            "levels": lay.levels,
            "bins": [[b.id, b.aisle, b.side, b.bay, b.level, b.x, b.y] for b in lay.bins],
            "doors": [{"id": d.id, "x": d.x, "y": d.y} for d in lay.doors],
            "pack_station": {"x": lay.pack_station.x, "y": lay.pack_station.y},
        }

    @app.get("/api/bins")
    def bins() -> dict[str, Any]:
        """ABC class of the product in each occupied bin (polled every few seconds)."""
        with state.live.lock:
            hub = state.live.sim.hub
            return {
                b: hub.products[hu.product_id].abc.value
                for b, hu in hub.bin_hu.items()
                if hu is not None
            }

    # -------------------------------------------------------------- live state
    @app.get("/api/kpi_history")
    def kpi_history() -> dict[str, Any]:
        return state.live.kpi_history()

    @app.get("/api/state")
    def get_state() -> dict[str, Any]:
        return state.live.frame()

    # ------------------------------------------------------ loads and sites
    @app.get("/api/loads/{vid}")
    def vehicle_load(vid: str) -> dict[str, Any]:
        """Orders on a truck (vehicle id or appointment id), or stops on a delivery tour."""
        with state.live.lock:
            try:
                return views.load(state.live.sim, vid)
            except KeyError:
                raise HTTPException(404, f"unknown vehicle {vid}") from None

    @app.get("/api/sites")
    def sites() -> list[dict[str, Any]]:
        """One tile per warehouse: the gauge state now and at the end of the day."""
        with state.live.lock:
            spec, sim = state.live.forecast(), state.live.sim
            now = {sid: views.site(sim, sid) for sid, _ in views.site_ids()}
        end_sim = views.end_of_day(spec)
        out = []
        for sid, name in views.site_ids():
            end = views.site(end_sim, sid)
            out.append(
                {
                    "id": sid,
                    "name": name,
                    "kind": end["kind"],
                    "pallets_now": now[sid]["stock"]["pallets"],
                    "pallets_end": end["stock"]["pallets"],
                    "eur_now": now[sid]["stock"]["eur"],
                    "eur_end": end["stock"]["eur"],
                    "state_now": now[sid]["state"],
                    "state_end": end["state"],
                }
            )
        return out

    @app.get("/api/sites/{sid}")
    def site(sid: str) -> dict[str, Any]:
        """Stock at one warehouse now and as the simulation expects it at the end of the day."""
        if sid not in dict(views.site_ids()):
            raise HTTPException(404, f"unknown site {sid}")
        with state.live.lock:
            spec = state.live.forecast()
            now = views.site(state.live.sim, sid)
        end = views.site(views.end_of_day(spec), sid)
        return {"id": sid, "name": dict(views.site_ids())[sid], "now": now, "end": end}

    @app.websocket("/ws")
    async def ws(socket: WebSocket) -> None:
        await socket.accept()
        try:
            while True:
                frame = await asyncio.to_thread(state.live.frame)
                frame["actions"] = [a.public() for a in state.actions.all()[:10]]
                await socket.send_json(frame)
                await asyncio.sleep(TICK_S)
        except (WebSocketDisconnect, RuntimeError):
            return

    @app.post("/api/time")
    def set_time(inp: TimeIn) -> dict[str, Any]:
        live = state.live
        if inp.speed is not None:
            if inp.speed not in SPEEDS:
                raise HTTPException(422, f"speed must be one of {SPEEDS}")
            live.speed = inp.speed
        if inp.jump == "start":
            live.reset()
        elif inp.jump == "next_disruption":
            t = live.next_disruption_s()
            if t is None:
                raise HTTPException(409, "no further disruption today")
            live.jump_to(t + 1)
        if inp.playing is not None:
            live.playing = inp.playing
        return {"time": clock(live.now), "playing": live.playing, "speed": live.speed}

    @app.post("/api/disruptions")
    def inject(inp: DisruptionIn) -> dict[str, Any]:
        change = Change(kind=ChangeKind(inp.kind), at_s=0, target=inp.target, value=inp.value)
        outcomes = state.live.add_changes(change)
        if outcomes and outcomes[0][1] != "ok":
            raise HTTPException(409, outcomes[0][1])
        return {"applied": outcomes, "scenario_id": state.live.spec.id}

    # ------------------------------------------------------------------- chat
    @app.post("/api/chat")
    def chat(inp: ChatIn) -> StreamingResponse:
        agent = state.agent()
        conv = state.conversation(inp.conversation_id)
        state.live.playing = False  # forks stay valid while the dispatcher works

        def events() -> Iterator[str]:
            yield _sse({"type": "conversation", "id": conv.id})
            try:
                for ev in agent.ask(conv, inp.message):
                    yield _sse(ev)
            except Exception as exc:
                log.exception("chat failed")
                yield _sse({"type": "error", "message": str(exc)})
            for a in state.actions.all():
                state.store_action(a)

        return StreamingResponse(events(), media_type="text/event-stream")

    @app.get("/api/conversations/{cid}/trace")
    def trace(cid: str) -> list[dict[str, Any]]:
        conv = state.conversations.get(cid)
        if conv is None:
            raise HTTPException(404, "unknown conversation")
        return [_jsonable(asdict(e)) for e in conv.trace]

    @app.get("/api/scenarios/{sid}")
    def scenario(sid: str) -> Any:
        for conv in state.conversations.values():
            r = conv.ctx.scenarios.get(sid)
            if r is not None:
                return _jsonable(
                    {
                        "id": r.id,
                        "kpis": r.kpis,
                        "applied": r.applied,
                        "trucks": [asdict(t) for t in r.trucks],
                    }
                )
        raise HTTPException(404, "unknown scenario")

    # ---------------------------------------------------------------- actions
    @app.get("/api/actions")
    def actions() -> list[dict[str, Any]]:
        return [a.public() for a in state.actions.all()]

    @app.post("/api/actions/{aid}/approve")
    def approve(aid: str) -> dict[str, Any]:
        """The only way an action becomes approved. Approving applies it to the live day."""
        a = state.actions.get(aid)
        if a is None:
            raise HTTPException(404, "unknown action")
        try:
            state.actions.approve(aid)
            state.actions.apply(aid, state.live)
        except (ValueError, PermissionError) as exc:
            raise HTTPException(409, str(exc)) from exc
        state.store_action(a)
        return a.public()

    @app.post("/api/actions/{aid}/reject")
    def reject(aid: str) -> dict[str, Any]:
        a = state.actions.get(aid)
        if a is None:
            raise HTTPException(404, "unknown action")
        try:
            state.actions.reject(aid)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        state.store_action(a)
        return a.public()

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {
            "ok": True,
            "agent": bool(os.environ.get("ANTHROPIC_API_KEY")),
            "database": state.db_ok,
            "time": clock(state.live.now),
        }

    dist = ROOT / "frontend" / "dist"
    if dist.exists():
        app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

        @app.get("/{path:path}")
        def spa(path: str) -> FileResponse:
            f = dist / path
            return FileResponse(f if path and f.is_file() else dist / "index.html")

    return app


def _sse(ev: dict[str, Any]) -> str:
    return f"data: {json.dumps(_jsonable(ev), ensure_ascii=False)}\n\n"


app = create_app()
