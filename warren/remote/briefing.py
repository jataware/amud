"""Build the protocol's stable context objects from a live simulation.

The briefing is everything an agent should know before its first
observation — audience-scoped, versioned, and hashed so clients can cache by
revision and traces can record exactly what the agent was told.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any

from ..protocol.models import (
    PROTOCOL_VERSION,
    AgentBriefing,
    ScenarioManifest,
    ToolCatalogEntry,
)


def _canonical_hash(payload: Any) -> str:
    blob = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return "sha256:" + hashlib.sha256(blob.encode()).hexdigest()


def _describe(schema) -> str:
    if not schema.describe:
        return schema.name
    try:
        return schema.describe.format(
            **{name: f"the {name}" for name in schema.params}, actor="")
    except (KeyError, IndexError):
        return schema.describe


def build_tool_catalog(schemas: dict) -> list[ToolCatalogEntry]:
    """Static, provider-neutral action catalog: strict object schemas built
    from the same param declarations that drive validation. Dynamic
    candidates/availability stay in each envelope's affordances."""
    catalog = []
    for name in sorted(schemas):
        schema = schemas[name]
        if schema.hidden:
            continue
        properties = {pname: dict(spec.schema())
                      for pname, spec in schema.params.items()}
        required = [pname for pname, spec in schema.params.items() if spec.required]
        catalog.append(ToolCatalogEntry(
            name=name,
            description=_describe(schema),
            input_schema={
                "type": "object",
                "properties": properties,
                "required": required,
                "additionalProperties": False,
            },
            lane=schema.lane,
            durative=schema.duration is not None or schema.plan is not None,
        ))
    return catalog


def build_briefing(sim, agent_id: str, *, run_id: str, premise: str = "",
                   notes: str = "", revision: int = 1) -> AgentBriefing:
    entity = sim.world.get(agent_id)
    objectives = [goal.agent_view() for goal in sim.goals
                  if goal.visible_to(agent_id)]
    catalog = [entry.to_dict() for entry in build_tool_catalog(sim.engine.schemas)]
    spec = getattr(sim.observer, "spec", None)
    conventions: dict[str, Any] = {
        "grid_naming": "cells are '<space>:<x>,<y>'; x grows east, y grows south",
        "decision": "answer each observation with exactly one command: "
                    "an action, a sleep, or a noop",
    }
    if spec is not None:
        conventions["sight_radius"] = spec.sight
        conventions["budgets"] = {"max_sight": spec.max_sight,
                                  "max_messages": spec.max_messages,
                                  "max_inventory": spec.max_inventory}
    content = {
        "agent_id": agent_id, "role": entity.template, "name": entity.name,
        "scenario": sim.name, "premise": premise, "objectives": objectives,
        "tool_catalog": catalog, "conventions": conventions, "notes": notes,
    }
    return AgentBriefing(
        briefing_id=f"{run_id}/{agent_id}",
        revision=revision,
        content_hash=_canonical_hash(content),
        **content,
    )


def build_manifest(sim, *, params: dict[str, Any] | None = None,
                   desc: str = "") -> ScenarioManifest:
    from .. import __version__
    from ..perception.text import OBS_VERSION

    ruleset = {
        "actions": {name: {p: spec.schema() for p, spec in schema.params.items()}
                    for name, schema in sorted(sim.engine.schemas.items())},
        "goals": sorted(goal.id for goal in sim.goals),
        "places": len(sim.world.by_kind("place")),
    }
    return ScenarioManifest(
        protocol=PROTOCOL_VERSION,
        scenario=sim.name,
        engine_version=__version__,
        obs_version=OBS_VERSION,
        seed=sim.seed,
        params=dict(params or {}),
        ruleset_hash=_canonical_hash(ruleset),
        desc=desc,
    )
