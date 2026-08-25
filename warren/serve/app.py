"""FastAPI host: run scenarios paced to the wall clock, stream trace records
to any number of spectators over WebSockets.

The wire format is exactly the trace format — a spectator joining late gets
the full history (header, genesis, every event so far) and then the live
tail; the viewer treats both identically. Followers/god-mode are client-side.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
import asyncio
import importlib
import inspect
import itertools
import json
import logging
import pkgutil

from fastapi import Body, FastAPI, HTTPException, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse

from ..protocol import Command, PROTOCOL_VERSION
from ..remote import (
    AgentMailbox,
    RemoteRunner,
    build_briefing,
    build_manifest,
    envelope_factory_for,
    install_outcome_bridge,
)
from ..viz.html import live_html
from ..viz.trace import TraceRecorder
from .store import InMemoryRunStore, LeaseConflict


def discover_scenarios() -> dict[str, Any]:
    """Import every module in the top-level ``scenarios`` package that
    exposes ``build_scenario``."""
    out: dict[str, Any] = {}
    try:
        import scenarios
    except ImportError:
        return out
    for info in pkgutil.iter_modules(scenarios.__path__):
        module = importlib.import_module(f"scenarios.{info.name}")
        if hasattr(module, "build_scenario"):
            out[info.name] = module
    return out


SUBSCRIBER_QUEUE_LIMIT = 4096   # a spectator this far behind gets disconnected
WS_CLOSE_LAGGED = 1013          # "try again later": reconnect with ?since=<cursor>

logger = logging.getLogger("warren.serve")


@dataclass
class LiveRun:
    run_id: str
    scenario_name: str
    seed: int
    pace: float | None
    skin: str | None = None
    history: list[dict] = field(default_factory=list)   # index == cursor
    subscribers: list[asyncio.Queue] = field(default_factory=list)
    status: str = "running"
    task: Any = None
    sim: Any = None
    manifest: Any = None
    mailboxes: dict[str, AgentMailbox] = field(default_factory=dict)
    briefings: dict[str, Any] = field(default_factory=dict)

    def broadcast(self, record: dict) -> None:
        self.history.append(record)
        for queue in list(self.subscribers):
            try:
                queue.put_nowait(record)
            except asyncio.QueueFull:
                # bounded queues: a stalled spectator is cut loose rather
                # than buffering the rest of the run in memory. Drop one
                # buffered record to make room for a terminal "lagged"
                # frame, so the socket handler closes the connection
                # promptly instead of heartbeating forever.
                self.subscribers.remove(queue)
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:  # pragma: no cover - full above
                    pass
                queue.put_nowait({"kind": "lagged", "cursor": len(self.history)})


async def spectator_stream(ws, run: LiveRun, since: int = 0) -> None:
    """Spectator loop: replay history from the cursor, then the live tail.
    A spectator that falls SUBSCRIBER_QUEUE_LIMIT records behind receives a
    ``lagged`` frame (injected by ``LiveRun.broadcast``) and is closed with
    WS_CLOSE_LAGGED — it can reconnect with ``?since=<cursor>`` to resume."""
    await ws.accept()
    queue: asyncio.Queue = asyncio.Queue(maxsize=SUBSCRIBER_QUEUE_LIMIT)
    # snapshot history from the cursor, then subscribe — no gap, no dupes
    history = list(run.history)[max(0, since):]
    run.subscribers.append(queue)
    try:
        ended = False
        for record in history:
            await ws.send_text(json.dumps(record, separators=(",", ":")))
            ended = ended or record.get("kind") == "end"
        # `end` is a terminal protocol frame: close instead of holding the
        # subscription (and the queue) open forever
        while not ended:
            try:
                record = await asyncio.wait_for(queue.get(), timeout=15.0)
            except asyncio.TimeoutError:
                await ws.send_text('{"kind":"heartbeat"}')
                continue
            if record.get("kind") == "lagged":
                # broadcast() already unsubscribed this queue; tell the
                # client why it is being dropped and close immediately
                await ws.send_text(json.dumps(record, separators=(",", ":")))
                await ws.close(code=WS_CLOSE_LAGGED,
                               reason="lagged: reconnect with ?since=<cursor>")
                return
            await ws.send_text(json.dumps(record, separators=(",", ":")))
            ended = record.get("kind") == "end"
        await ws.close()
    except WebSocketDisconnect:
        pass
    finally:
        if queue in run.subscribers:
            run.subscribers.remove(queue)


def create_app(*, lease_ttl_s: float = 300.0):
    app = FastAPI(title="warren")
    modules = discover_scenarios()
    runs: dict[str, LiveRun] = {}
    run_counter = itertools.count(1)

    def start_run(scenario_name: str, seed: int, pace: float | None, *,
                  controlled_agents: list[str] | None = None,
                  npc_policy: str = "solution") -> LiveRun:
        """Agent control is explicit: ``controlled_agents`` are driven over
        the remote protocol, ``npc_policy`` decides everyone else —
        "solution" attaches the scenario's bundled runners, "none" leaves
        them unassigned (they no-op)."""
        module = modules.get(scenario_name)
        if module is None:
            raise KeyError(f"unknown scenario {scenario_name!r}; "
                           f"available: {sorted(modules)}")
        scenario = module.build_scenario(seed=seed)
        controlled = list(controlled_agents or [])
        unknown = [a for a in controlled
                   if a not in scenario.agent_ids and a not in scenario.npc_ids]
        if unknown:
            raise KeyError(f"unknown agents: {unknown}")

        runners = {}
        if npc_policy == "solution" and hasattr(module, "solution_runners"):
            fn = module.solution_runners
            params = inspect.signature(fn).parameters
            wants_scenario = any(p.name == "scenario" for p in params.values())
            runners = fn(scenario) if wants_scenario else fn()
        for agent in controlled:
            runners.pop(agent, None)   # remote control wins over solution crew

        sim = scenario.simulation(seed=seed, runners=runners)
        run = LiveRun(f"run-{next(run_counter)}", scenario_name, seed, pace,
                      skin=scenario.meta.get("skin"))
        run.sim = sim
        run.manifest = build_manifest(sim, params={"controlled_agents": controlled,
                                                   "npc_policy": npc_policy},
                                      desc=scenario.desc)
        deadline = sim.config.decision_timeout_s
        for agent in controlled:
            mailbox = AgentMailbox(run.run_id, agent,
                                   action_names=set(sim.engine.schemas))
            sim.attach(agent, RemoteRunner(mailbox, envelope_factory=envelope_factory_for(
                run.run_id, agent, deadline_s=deadline)))
            run.mailboxes[agent] = mailbox
            run.briefings[agent] = build_briefing(
                sim, agent, run_id=run.run_id, premise=scenario.desc,
                notes=scenario.briefs.get(agent)
                      or scenario.briefs.get(sim.world.get(agent).template)
                      or scenario.briefs.get("*", ""))
        if run.mailboxes:
            install_outcome_bridge(sim, run.mailboxes)

        recorder = TraceRecorder(sim, {"desc": scenario.desc, "npcs": scenario.npc_ids,
                                       **scenario.meta})
        for record in recorder.records:  # header/genesis emitted at construction
            run.broadcast(record)
        recorder.sink(run.broadcast)

        async def drive():
            try:
                run.status = await sim.arun(pace=pace)
            finally:
                try:
                    run.status = sim.mission_status()
                    recorder.finish()
                finally:
                    for mailbox in run.mailboxes.values():
                        mailbox.close()

        def observe(task: asyncio.Task) -> None:
            # a crashed sim task must be observed: log it and set a truthful
            # terminal status, so clients see "run ended: crashed" instead of
            # a mailbox-closed run that still claims to be "running"
            if task.cancelled():
                if run.status == "running":
                    run.status = "cancelled"
                return
            exc = task.exception()
            if exc is not None:
                logger.error("run %s crashed", run.run_id, exc_info=exc)
                run.status = "crashed"

        run.task = asyncio.create_task(drive())
        run.task.add_done_callback(observe)
        runs[run.run_id] = run
        return run

    @app.get("/", response_class=HTMLResponse)
    async def index():
        rows = "".join(
            f"<li><code>{name}</code> — {module.build_scenario.__module__}"
            f" <form style='display:inline' method='post' action='/runs?scenario={name}'>"
            f"<button>start</button></form></li>"
            for name, module in sorted(modules.items())
        )
        live = "".join(
            f"<li><a href='/runs/{r.run_id}/viewer'>{r.run_id}</a> · {r.scenario_name}"
            f" · {r.status}</li>" for r in runs.values()
        )
        return (f"<h1>warren</h1><h2>scenarios</h2><ul>{rows}</ul>"
                f"<h2>runs</h2><ul>{live}</ul>")

    @app.post("/runs")
    async def create_run(scenario: str, seed: int = 0, pace: float = 4.0):
        try:
            run = start_run(scenario, seed, pace)
        except KeyError as exc:
            raise HTTPException(404, str(exc))
        return {"run_id": run.run_id, "viewer": f"/runs/{run.run_id}/viewer",
                "ws": f"/runs/{run.run_id}/ws"}

    # ------------------------------------------------- agent control plane v1
    store = InMemoryRunStore(ttl_s=lease_ttl_s)
    app.state.runs = runs
    app.state.store = store

    @app.middleware("http")
    async def protocol_header(request, call_next):
        if request.url.path.startswith("/v1/"):
            # negotiation is enforced, not just advertised: a request that
            # names a protocol we do not speak is refused; an absent header
            # is accepted (the response header tells the client what we speak)
            claimed = request.headers.get("X-Warren-Protocol")
            if claimed is not None and claimed != PROTOCOL_VERSION:
                return JSONResponse(
                    status_code=409,
                    content={"detail": f"protocol mismatch: server speaks "
                                       f"{PROTOCOL_VERSION}, client sent {claimed}"},
                    headers={"X-Warren-Protocol": PROTOCOL_VERSION})
        response = await call_next(request)
        if request.url.path.startswith("/v1/"):
            response.headers["X-Warren-Protocol"] = PROTOCOL_VERSION
        return response

    def _run_or_404(run_id: str) -> LiveRun:
        run = runs.get(run_id)
        if run is None:
            raise HTTPException(404, "no such run")
        return run

    def _mailbox_or_404(run: LiveRun, agent_id: str) -> AgentMailbox:
        mailbox = run.mailboxes.get(agent_id)
        if mailbox is None:
            raise HTTPException(404, f"{agent_id} is not remotely controlled in this run")
        return mailbox

    def _check_lease(run: LiveRun, agent_id: str, lease: str) -> None:
        if not store.validate(run.run_id, agent_id, lease):
            raise HTTPException(403, "invalid or missing lease")

    @app.post("/v1/runs")
    async def v1_create_run(scenario: str, seed: int = 0,
                            pace: float | None = None,
                            body: dict = Body(default={})):
        try:
            run = start_run(scenario, seed, pace,
                            controlled_agents=body.get("controlled_agents") or [],
                            npc_policy=body.get("npc_policy", "solution"))
        except KeyError as exc:
            raise HTTPException(404, str(exc))
        return {"run_id": run.run_id, "protocol": PROTOCOL_VERSION,
                "manifest": run.manifest.to_dict(),
                "controlled_agents": sorted(run.mailboxes),
                "viewer": f"/runs/{run.run_id}/viewer"}

    @app.get("/v1/runs/{run_id}")
    async def v1_run(run_id: str):
        run = _run_or_404(run_id)
        return {"run_id": run.run_id, "status": run.status,
                "manifest": run.manifest.to_dict() if run.manifest else None,
                "controlled_agents": sorted(run.mailboxes)}

    @app.post("/v1/runs/{run_id}/agents/{agent_id}/claim")
    async def v1_claim(run_id: str, agent_id: str, lease: str | None = None,
                       protocol: str = PROTOCOL_VERSION):
        run = _run_or_404(run_id)
        _mailbox_or_404(run, agent_id)
        if protocol != PROTOCOL_VERSION:
            raise HTTPException(409, f"protocol mismatch: server speaks {PROTOCOL_VERSION}")
        if run.task is not None and run.task.done():
            # the store doesn't know the run ended — refuse here instead of
            # handing out a lease on a run that can never wake the agent
            raise HTTPException(410, f"run ended: {run.status}")
        try:
            token = store.claim(run_id, agent_id, lease=lease)
        except LeaseConflict as exc:
            raise HTTPException(409, str(exc))
        return {"lease": token,
                "briefing_revision": run.briefings[agent_id].revision}

    @app.post("/v1/runs/{run_id}/agents/{agent_id}/release")
    async def v1_release(run_id: str, agent_id: str, lease: str):
        """Free the agent's lease immediately (authenticated by the token);
        a subsequent claim with a different token succeeds."""
        run = _run_or_404(run_id)
        _mailbox_or_404(run, agent_id)
        _check_lease(run, agent_id, lease)
        store.release(run_id, agent_id, lease)
        return {"released": True}

    @app.get("/v1/runs/{run_id}/agents/{agent_id}/briefing")
    async def v1_briefing(run_id: str, agent_id: str, lease: str):
        run = _run_or_404(run_id)
        _mailbox_or_404(run, agent_id)
        _check_lease(run, agent_id, lease)
        return run.briefings[agent_id].to_dict()

    @app.get("/v1/runs/{run_id}/agents/{agent_id}/observations")
    async def v1_observations(run_id: str, agent_id: str, lease: str,
                              after: int = -1, wait: float = 25.0):
        from ..remote import RunEnded

        run = _run_or_404(run_id)
        mailbox = _mailbox_or_404(run, agent_id)
        _check_lease(run, agent_id, lease)
        try:
            envelope = await mailbox.next_envelope(after, wait_s=min(wait, 30.0))
        except RunEnded:
            raise HTTPException(410, f"run ended: {run.status}")
        if envelope is None:
            return Response(status_code=204)
        return envelope.to_dict()

    @app.post("/v1/runs/{run_id}/agents/{agent_id}/commands")
    async def v1_command(run_id: str, agent_id: str, lease: str,
                         body: dict = Body(...)):
        run = _run_or_404(run_id)
        mailbox = _mailbox_or_404(run, agent_id)
        _check_lease(run, agent_id, lease)
        try:
            command = Command.from_dict(body)
        except (KeyError, TypeError) as exc:
            raise HTTPException(422, f"malformed command: {exc}")
        return mailbox.submit(command).to_dict()

    @app.get("/v1/runs/{run_id}/agents/{agent_id}/commands/{command_id}")
    async def v1_receipt(run_id: str, agent_id: str, lease: str, command_id: str):
        run = _run_or_404(run_id)
        mailbox = _mailbox_or_404(run, agent_id)
        _check_lease(run, agent_id, lease)
        receipt = mailbox.receipt(command_id)
        if receipt is None:
            raise HTTPException(404, "unknown command id")
        return receipt.to_dict()

    @app.get("/runs")
    async def list_runs():
        return [
            {"run_id": r.run_id, "scenario": r.scenario_name, "seed": r.seed,
             "pace": r.pace, "status": r.status, "records": len(r.history),
             "spectators": len(r.subscribers)}
            for r in runs.values()
        ]

    @app.get("/runs/{run_id}/trace")
    async def trace(run_id: str, after: int = 0):
        """The spectator record stream as JSON, resumable by cursor — the
        same records the WebSocket carries and the JSONL trace stores."""
        run = runs.get(run_id)
        if run is None:
            raise HTTPException(404, "no such run")
        records = run.history[max(0, after):]
        return {"run_id": run_id, "cursor": max(0, after) + len(records),
                "records": records}

    @app.get("/runs/{run_id}/viewer", response_class=HTMLResponse)
    async def viewer(run_id: str):
        if run_id not in runs:
            raise HTTPException(404, "no such run")
        return live_html(f"/runs/{run_id}/ws", title=f"warren · {runs[run_id].scenario_name}",
                         skin=runs[run_id].skin)

    @app.websocket("/runs/{run_id}/ws")
    async def stream(ws: WebSocket, run_id: str, since: int = 0):
        """Spectator stream. ``since=<cursor>`` resumes after a reconnect
        (cursor = number of records already seen, i.e. the history index);
        heartbeats flow every 15 s so clients can detect a dead server."""
        run = runs.get(run_id)
        if run is None:
            await ws.close(code=4404)
            return
        await spectator_stream(ws, run, since)

    return app


def main() -> None:  # pragma: no cover
    import uvicorn

    uvicorn.run(create_app(), host="127.0.0.1", port=8000)


if __name__ == "__main__":  # pragma: no cover
    main()
