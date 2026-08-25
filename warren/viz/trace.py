"""Trace format: the single artifact for replay, scoring, and the viewer.

A trace is a stream of JSON records — the same records whether read from a
.jsonl file (replay) or a WebSocket (live spectators):

    {"kind": "header", "format": "warren-trace/1", scenario, theme, agents, ...}
    {"kind": "genesis", "world": {entities, relations}}
    {"kind": "event", ...}          # adjudicated outcome with its delta
    {"kind": "wake", ...}           # what an agent saw (text) and decided
    {"kind": "goals", ...}          # goal status/progress changed
    {"kind": "end", status, score, telemetry}

State at any time = genesis folded with every event delta up to that time.
No world snapshots per frame: hundreds of agents for hours stays tractable.
"""
from __future__ import annotations

from pathlib import Path
import platform
from typing import Any, Callable
import json

from ..core.events import Event, serialize_event
from ..core.world import serialize_world
from ..perception.text import OBS_VERSION
from ..runtime.simulation import Simulation, WakeRecord


TRACE_FORMAT = "warren-trace/1"


def _engine_version() -> str:
    from .. import __version__
    return __version__


class TraceRecorder:
    """Subscribes to a simulation and emits trace records to sinks.

    ``wake_text=False`` drops the observation text from wake records — the
    decision/outcome fields stay. Text dominates trace size on large crowds
    (~90% of bytes at 100 agents), so demos and benchmarks usually skip it;
    scientific runs keep it.
    """

    def __init__(self, sim: Simulation, scenario_meta: dict[str, Any] | None = None,
                 *, wake_text: bool = True):
        self.sim = sim
        self.wake_text = wake_text
        self.records: list[dict[str, Any]] = []
        self._sinks: list[Callable[[dict[str, Any]], None]] = []
        self._last_goals: str = ""
        self._emit(self._header(scenario_meta or {}))
        self._emit({"kind": "genesis", "world": serialize_world(sim.world)})
        self._emit_goals(force=True)
        sim.on_event(self._on_event)
        sim.on_wake(self._on_wake)

    def sink(self, fn: Callable[[dict[str, Any]], None]) -> None:
        self._sinks.append(fn)

    def finish(self) -> None:
        # goals are evaluated after the last event flushes, so the terminal
        # goal state isn't in any event-driven goals record — emit it now
        self._emit_goals()
        self._emit({
            "kind": "end",
            "t": self.sim.time,
            "status": self.sim.mission_status(),
            "score": self.sim.mission_score(),
            "telemetry": dict(self.sim.telemetry),
        })

    def write_jsonl(self, path: str | Path) -> Path:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w") as fh:
            for record in self.records:
                fh.write(json.dumps(record, separators=(",", ":")) + "\n")
        return path

    # ---------------------------------------------------------------- hooks
    def _header(self, meta: dict[str, Any]) -> dict[str, Any]:
        observer = self.sim.observer
        theme = getattr(observer, "theme", None)
        spec = getattr(observer, "spec", None)
        return {
            "kind": "header",
            "format": TRACE_FORMAT,
            "obs_version": OBS_VERSION,
            "engine_version": _engine_version(),
            "python": platform.python_version(),
            "scenario": self.sim.name,
            "desc": meta.get("desc", ""),
            "seed": self.sim.seed,
            "agents": [a for a in self.sim.agent_ids if a not in meta.get("npcs", ())],
            "npcs": list(meta.get("npcs", ())),
            "sight": getattr(spec, "sight", 0),
            "theme": theme.to_json() if theme is not None else {},
            "meta": {k: v for k, v in meta.items() if k not in ("desc", "npcs")},
        }

    def _on_event(self, event: Event) -> None:
        self._emit({"kind": "event", **serialize_event(event)})
        self._emit_goals()

    def _on_wake(self, record: WakeRecord) -> None:
        observation = record.observation
        text = ""
        if self.wake_text:
            text = getattr(observation, "text", "") or (
                observation.get("text", "") if isinstance(observation, dict) else "")
        payload = {
            "kind": "wake",
            "t": record.time,
            "agent": record.agent,
            "reason": record.reason,
            "decision": record.decision,
            "outcome": record.outcome,
            "text": text,
        }
        if record.remote:
            payload["remote"] = record.remote   # observation/command id audit chain
        self._emit(payload)

    def _emit_goals(self, force: bool = False) -> None:
        views = [goal.view() for goal in self.sim.goals]
        key = json.dumps(views, sort_keys=True)
        if force or key != self._last_goals:
            self._last_goals = key
            self._emit({"kind": "goals", "t": self.sim.time, "goals": views})

    def _emit(self, record: dict[str, Any]) -> None:
        self.records.append(record)
        for sink in self._sinks:
            sink(record)


def record_run(
    scenario,
    *,
    seed: int = 0,
    runners: dict[str, Any] | None = None,
    until_ms: int | None = None,
    out: str | Path | None = None,
) -> tuple[Simulation, TraceRecorder]:
    """Run a scenario to completion while recording a trace."""
    sim = scenario.simulation(seed=seed, runners=runners or {})
    recorder = TraceRecorder(sim, {"desc": scenario.desc, "npcs": scenario.npc_ids,
                                   **scenario.meta})
    sim.run(until_ms=until_ms)
    recorder.finish()
    if out is not None:
        recorder.write_jsonl(out)
    return sim, recorder
