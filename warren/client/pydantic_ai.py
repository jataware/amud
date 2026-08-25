"""pydantic-ai adapter: a WARREN agent policy backed by a pydantic_ai.Agent.

The briefing becomes stable instructions (one Agent per briefing hash, so
prompt caching works); each envelope becomes one user turn; the model answers
with a structured ``Decision``. Usage::

    from warren.client.driver import drive_agents
    from warren.client.pydantic_ai import pydantic_ai_policy

    policy = pydantic_ai_policy("anthropic:claude-opus-5")
    await drive_agents(run, {"engineer-1": policy})

Any pydantic-ai model works — including ``TestModel``/``FunctionModel`` for
offline tests. Requires the ``pydantic-ai`` extra.
"""
from __future__ import annotations

import json
from typing import Any

from pydantic import BaseModel, Field
from pydantic_ai import Agent

from ..protocol import AgentBriefing, ObservationEnvelope
from .driver import AgentPolicy, ClientDecision


class Decision(BaseModel):
    """The model's answer to one observation."""

    reason: str = Field(default="", description="One line: why this decision.")
    action: str | None = Field(
        default=None, description="An action name from the catalog, or null to wait.")
    args: dict[str, Any] = Field(
        default_factory=dict, description="Arguments for the action.")
    sleep_ms: int | None = Field(
        default=None, description="If not acting: how long to wait (ms).")

    note_to_self: str = Field(
        default="", description="Short memory carried into your next decision.")


def render_briefing(briefing: AgentBriefing) -> str:
    lines = [
        f"You are {briefing.name} ({briefing.role}) in the simulation "
        f"'{briefing.scenario}'.",
        briefing.premise,
        "",
        "## Your objectives",
    ]
    for objective in briefing.objectives or [{"description": "(none stated — behave in role)"}]:
        deadline = objective.get("deadline_ms")
        lines.append(f"- {objective.get('description') or objective.get('id')}"
                     + (f" (deadline t={deadline / 1000:g}s)" if deadline else ""))
    if briefing.notes:
        lines += ["", "## Your role brief", briefing.notes]
    lines += ["", "## Actions you may be able to take"]
    for tool in briefing.tool_catalog:
        schema = json.dumps(tool["input_schema"].get("properties", {}),
                            separators=(",", ":"))
        lines.append(f"- {tool['name']}: {tool['description']} params={schema}")
    lines += [
        "",
        "## Conventions",
        json.dumps(briefing.conventions, indent=1),
        "",
        "Each observation shows what you currently perceive and which actions "
        "are available *right now* with valid argument choices. Answer every "
        "observation with exactly one Decision: an action with args, or a "
        "sleep, or neither (wait for events). Prefer the concrete suggestions "
        "when they match your intent. If you are busy, you can only take "
        "voice-lane actions until you finish.",
    ]
    return "\n".join(lines)


def render_envelope(envelope: ObservationEnvelope, *, memory: str = "") -> str:
    parts = [envelope.text or json.dumps(envelope.observation, indent=1)]
    if envelope.affordances:
        parts += ["", "Available right now (with valid choices):",
                  json.dumps(envelope.affordances, separators=(",", ":"))]
    if memory:
        parts += ["", f"Your note to self from last time: {memory}"]
    return "\n".join(parts)


def pydantic_ai_policy(model: Any, *, instructions_extra: str = "",
                       retries: int = 1) -> AgentPolicy:
    """Build an ``AgentPolicy`` from any pydantic-ai model (string id, Model
    instance, TestModel, FunctionModel…). Stateless between observations
    except for the model's own ``note_to_self`` line — envelopes are designed
    to be self-contained. Notes are keyed per (briefing, agent), so one
    policy object reused across runs never leaks run-1's note into run-2."""
    agents: dict[str, Agent] = {}
    memory: dict[str, str] = {}

    def memory_key(briefing: AgentBriefing) -> str:
        # briefing_id is "<run>/<agent>": run-scoped by construction; the
        # content hash guards against briefing changes within a run id
        return f"{briefing.briefing_id}@{briefing.content_hash}"

    def agent_for(briefing: AgentBriefing) -> Agent:
        agent = agents.get(briefing.content_hash)
        if agent is None:
            instructions = render_briefing(briefing)
            if instructions_extra:
                instructions += "\n" + instructions_extra
            agent = Agent(model, output_type=Decision,
                          instructions=instructions, retries=retries)
            agents[briefing.content_hash] = agent
        return agent

    async def policy(briefing: AgentBriefing,
                     envelope: ObservationEnvelope) -> ClientDecision:
        agent = agent_for(briefing)
        key = memory_key(briefing)
        prompt = render_envelope(envelope, memory=memory.get(key, ""))
        result = await agent.run(prompt)
        decision: Decision = result.output
        memory[key] = decision.note_to_self
        return ClientDecision(action=decision.action, args=decision.args,
                              sleep_ms=decision.sleep_ms, reason=decision.reason)

    return policy
