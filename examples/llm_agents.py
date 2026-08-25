"""Drive a WARREN scenario with Claude-powered agents.

    export ANTHROPIC_API_KEY=...        # or `ant auth login`
    python examples/llm_agents.py bridge_repair --agents engineer-1 medic-1

Each named agent gets an async LLM runner; the rest keep their scripted
solution runners (if any). Because Simulation.arun gathers decisions
concurrently, all LLM calls in a wake batch overlap. Writes a trace +
viewer HTML to runs/<scenario>_llm.html when the run ends.
"""
from __future__ import annotations

from pathlib import Path
import argparse
import asyncio
import importlib
import inspect
import json
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import anthropic

from warren.runtime import Act, Sleep
from warren.viz import TraceRecorder, export_html

MODEL = "claude-opus-5"

SYSTEM = """\
You are playing an agent in a multiplayer text simulation. Each time you wake
you receive an observation: where you are, what you see, your goals, messages,
and the actions available to you (with valid choices enumerated).

Decide ONE thing to do. Prefer actions that advance the pending goals.
Cooperate with other agents; use messages when coordination helps.
If nothing useful can be done right now, wait."""

DECISION_SCHEMA = {
    "type": "json_schema",
    "schema": {
        "type": "object",
        "properties": {
            "reason": {"type": "string", "description": "One short sentence."},
            "action": {"type": ["string", "null"],
                       "description": "Action name from the observation, or null to wait."},
            "args_json": {"type": "string",
                          "description": "JSON object of arguments for the action, e.g. {\"dest\": \"bridge_deck\"}."},
            "wait_ms": {"type": ["integer", "null"],
                        "description": "If waiting: how long, in simulated ms."},
        },
        "required": ["reason", "action", "args_json", "wait_ms"],
        "additionalProperties": False,
    },
}


class ClaudeRunner:
    """Async runner: one Claude conversation per agent, decisions as JSON."""

    def __init__(self, client: anthropic.AsyncAnthropic, agent_id: str,
                 *, model: str = MODEL, history_turns: int = 6, verbose: bool = True):
        self.client = client
        self.agent_id = agent_id
        self.model = model
        # complete (observation, decision) turn pairs — truncation drops whole
        # pairs so the provider never sees an orphaned assistant message
        self.turns: list[tuple[str, str]] = []
        self.history_turns = history_turns
        self.verbose = verbose

    def _messages(self, observation_text: str) -> list[dict]:
        messages: list[dict] = []
        for user_text, assistant_text in self.turns[-(self.history_turns - 1):]:
            messages.append({"role": "user", "content": user_text})
            messages.append({"role": "assistant", "content": assistant_text})
        messages.append({"role": "user", "content": observation_text})
        return messages

    async def __call__(self, observation):
        try:
            response = await self.client.messages.create(
                model=self.model,
                max_tokens=2048,
                system=[{"type": "text", "text": SYSTEM,
                         "cache_control": {"type": "ephemeral"}}],
                messages=self._messages(observation.text),
                output_config={"format": DECISION_SCHEMA, "effort": "low"},
            )
        except anthropic.APIStatusError as exc:
            # failed calls leave no partial turn in history
            print(f"[{self.agent_id}] api error {exc.status_code}; waiting", file=sys.stderr)
            return Sleep(4_000)
        if response.stop_reason == "refusal":
            return Sleep(4_000)   # refusals are not recorded as turns either

        text = next((b.text for b in response.content if b.type == "text"), "{}")
        self.turns.append((observation.text, text))
        self.turns = self.turns[-self.history_turns:]
        try:
            decision = json.loads(text)
            if self.verbose:
                print(f"[{self.agent_id}] {decision.get('action') or 'wait'} — "
                      f"{decision.get('reason', '')}")
            if decision.get("action"):
                return Act(decision["action"], json.loads(decision["args_json"] or "{}"))
            return Sleep(int(decision.get("wait_ms") or 4_000))
        except (json.JSONDecodeError, TypeError, KeyError) as exc:
            print(f"[{self.agent_id}] bad decision payload: {exc}", file=sys.stderr)
            return None


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("scenario", nargs="?", default="bridge_repair")
    parser.add_argument("--agents", nargs="*", default=None,
                        help="Agent ids to hand to Claude (default: all non-NPC agents)")
    parser.add_argument("--model", default=MODEL)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--until", type=int, default=600_000, help="Sim-ms budget")
    parser.add_argument("--pace", type=float, default=None,
                        help="Couple sim time to wall clock (e.g. 4.0 = 4x real time)")
    args = parser.parse_args()

    module = importlib.import_module(f"scenarios.{args.scenario}")
    scenario = module.build_scenario(seed=args.seed)

    runners = {}
    if hasattr(module, "solution_runners"):
        fn = module.solution_runners
        wants = any(p.name == "scenario" for p in inspect.signature(fn).parameters.values())
        runners = fn(scenario) if wants else fn()

    client = anthropic.AsyncAnthropic()
    llm_agents = args.agents if args.agents is not None else list(scenario.agent_ids)
    for agent_id in llm_agents:
        runners[agent_id] = ClaudeRunner(client, agent_id, model=args.model)

    sim = scenario.simulation(seed=args.seed, runners=runners)
    recorder = TraceRecorder(sim, {"desc": scenario.desc, "npcs": scenario.npc_ids})
    status = await sim.arun(until_ms=args.until, pace=args.pace)
    recorder.finish()

    out = ROOT / "runs" / f"{args.scenario}_llm.html"
    export_html(recorder.records, out)
    print(f"\n{args.scenario}: {status} · score {sim.mission_score():.2f} · "
          f"t={sim.time / 1000:.1f}s · viewer: {out}")


if __name__ == "__main__":
    asyncio.run(main())
