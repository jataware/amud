"""Observation building.

What an agent perceives is a scenario knob (`PerceptionSpec`), not an
accident of implementation: sight is an explicit radius over the place
graph/lattice, hidden state is declared, and everything is built from indexes
— never a whole-world scan.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ..core.actions import tools_for
from ..core.events import Event, PROGRESS, SYSTEM
from ..core.world import Entity, World
from ..space.grid import Pos
from ..space.path import cells_in_radius, coord_index
from .theme import Theme
from .text import render_text


@dataclass(frozen=True)
class PerceptionSpec:
    sight: int = 0                     # 0 = own place only; N = radius in cells/hops
    minimap: bool = True
    minimap_radius: int = 3
    hide_state: tuple[str, ...] = ()   # state fields never shown ("_" prefix always hidden)
    # size budgets: a crowded cell or message burst must produce a bounded
    # prompt, not an unbounded one — overflow is summarized as counts
    max_sight: int = 40
    max_messages: int = 12
    max_inventory: int = 20


@dataclass
class Observation:
    agent: str
    time: int
    reason: str
    mission_status: str
    busy: list[dict[str, Any]]
    you: dict[str, Any]                # the actor's own filtered view
    place: dict[str, Any]
    aboard: dict[str, Any] | None
    sight: list[dict[str, Any]]        # visible entities, grouped info inline
    inventory: list[dict[str, Any]]
    exits: list[dict[str, Any]]
    minimap: str
    messages: list[dict[str, Any]]
    goals: list[dict[str, Any]]
    events: list[dict[str, Any]]
    tools: list[dict[str, Any]]
    omitted: dict[str, int] = None     # truncation counts per section
    text: str = ""

    def __getitem__(self, key: str) -> Any:
        return getattr(self, key)

    def to_dict(self) -> dict[str, Any]:
        return {
            "agent": self.agent, "time": self.time, "reason": self.reason,
            "mission_status": self.mission_status, "busy": self.busy,
            "you": self.you, "place": self.place,
            "aboard": self.aboard,
            "sight": self.sight, "inventory": self.inventory, "exits": self.exits,
            "minimap": self.minimap, "messages": self.messages, "goals": self.goals,
            "events": self.events, "tools": self.tools,
            "omitted": self.omitted or {}, "text": self.text,
        }


class Perception:
    """Observer the runtime calls at each wake."""

    def __init__(self, spec: PerceptionSpec | None = None, theme: Theme | None = None):
        self.spec = spec or PerceptionSpec()
        self.theme = theme or Theme()
        # per-agent visible set from each agent's previous observation: a
        # despawned entity can never be visible in the *current* world, so
        # witnessing a departure needs a memory of what was in sight before
        self._last_visible: dict[str, frozenset[str]] = {}

    def build(self, sim, agent_id: str, reason: str) -> Observation:
        world: World = sim.world
        here = world.place_of(agent_id)
        visible_places = (
            cells_in_radius(world, here, self.spec.sight) if here and self.spec.sight
            else ([here] if here else [])
        )

        sight: list[dict[str, Any]] = []
        visible_ids: set[str] = set()
        for place_id in visible_places:
            for entity in world.occupants(place_id):
                if entity.id == agent_id:
                    continue
                visible_ids.add(entity.id)
                sight.append(self._entity_view(world, entity, at=place_id))
                for held in world.held_by(entity.id):
                    visible_ids.add(held.id)
                    sight.append(self._entity_view(world, held, at=place_id, held_by=entity.id))
                # passengers aboard visible vehicles are visible too
                if entity.kind != "place":
                    for aboard in world.occupants(entity.id):
                        if aboard.id == agent_id:
                            continue
                        visible_ids.add(aboard.id)
                        sight.append(self._entity_view(world, aboard, at=place_id, aboard=entity.id))

        inventory = [self._entity_view(world, item) for item in world.held_by(agent_id)]

        omitted: dict[str, int] = {}
        if len(sight) > self.spec.max_sight:
            omitted["sight"] = len(sight) - self.spec.max_sight
            sight = sight[:self.spec.max_sight]
        if len(inventory) > self.spec.max_inventory:
            omitted["inventory"] = len(inventory) - self.spec.max_inventory
            inventory = inventory[:self.spec.max_inventory]
        exits = self._exits(world, here) if here else []
        minimap = (self._minimap(world, here, visible_ids)
                   if here and self.spec.minimap else "")

        # events are witnessed against everything in sight — occupants, held
        # items, passengers, *and* the visible place entities themselves (a
        # route closing at your own cell touches only places) — plus what was
        # in sight at the previous observation, so despawns are witnessed too
        event_scope = visible_ids | set(visible_places)
        previously_visible = self._last_visible.get(agent_id, frozenset())
        recent_events, events_omitted = sim.events_for_observation(agent_id)
        events = [
            self._event_view(event, agent_id, visible_ids)
            for event in recent_events
            if self._event_visible(event, agent_id, event_scope, previously_visible)
        ]
        if events_omitted:
            omitted["events"] = events_omitted
        self._last_visible[agent_id] = frozenset(event_scope)

        busy = sim.busy_info(agent_id) if hasattr(sim, "busy_info") else []

        messages = sim.consume_inbox(agent_id)
        if len(messages) > self.spec.max_messages:
            omitted["messages"] = len(messages) - self.spec.max_messages
            messages = messages[-self.spec.max_messages:]   # keep the newest

        container = world.container_of(agent_id)
        aboard = None
        if container is not None and container != here:
            aboard = self._entity_view(world, world.get(container))

        observation = Observation(
            agent=agent_id,
            time=sim.time,
            reason=reason,
            mission_status=sim.mission_status(),
            busy=busy,
            you=self._entity_view(world, world.get(agent_id)),
            place=self._place_view(world, here),
            aboard=aboard,
            sight=sight,
            inventory=inventory,
            exits=exits,
            minimap=minimap,
            messages=messages,
            goals=[goal.agent_view() for goal in sim.goals if goal.visible_to(agent_id)],
            events=events,
            omitted=omitted,
            tools=tools_for(sim.engine.schemas, world, agent_id, time=sim.time, seed=sim.seed,
                            skip_lanes=frozenset(b["lane"] for b in busy)),
        )
        observation.text = render_text(observation, world.get(agent_id))
        return observation

    # ------------------------------------------------------------------ views
    def _visible_state(self, entity: Entity) -> dict[str, Any]:
        return {
            key: value
            for key, value in sorted(entity.state.items())
            if not key.startswith("_") and key not in self.spec.hide_state
        }

    def _entity_view(
        self, world: World, entity: Entity, *, at: str | None = None,
        held_by: str | None = None, aboard: str | None = None,
    ) -> dict[str, Any]:
        view: dict[str, Any] = {
            "id": entity.id,
            "kind": entity.kind,
            "name": entity.name,
        }
        if entity.template:
            view["template"] = entity.template
        if entity.desc:
            view["desc"] = entity.desc
        state = self._visible_state(entity)
        if state:
            view["state"] = state
        if at:
            view["at"] = at
        if held_by:
            view["held_by"] = held_by
        if aboard:
            view["aboard"] = aboard
        return view

    def _place_view(self, world: World, place_id: str | None) -> dict[str, Any]:
        if place_id is None:
            return {}
        return self._entity_view(world, world.get(place_id))

    def _exits(self, world: World, here: str) -> list[dict[str, Any]]:
        views = []
        here_pos: Pos | None = world.get(here).component("pos")
        for route in world.adjacent_places(here, only_open=False):
            view: dict[str, Any] = {"to": route.dst, "open": route.state.get("open", True)}
            blocker = route.state.get("blocked_by")
            if blocker:
                view["blocked_by"] = blocker
            dest = world.maybe(route.dst)
            dest_pos: Pos | None = dest.component("pos") if dest else None
            if here_pos and dest_pos and here_pos.space == dest_pos.space:
                view["dir"] = _direction(here_pos, dest_pos)
            if dest is not None and dest.name != dest.id:
                view["name"] = dest.name
            views.append(view)
        return views

    def _minimap(self, world: World, here: str, visible_ids: set[str]) -> str:
        pos: Pos | None = world.get(here).component("pos")
        if pos is None or not pos.tile:
            return ""
        index = coord_index(world, pos.space)
        radius = self.spec.minimap_radius
        rows = []
        for dy in range(-radius, radius + 1):
            row = []
            for dx in range(-radius, radius + 1):
                cell_id = index.get((pos.x + dx, pos.y + dy))
                if cell_id is None:
                    row.append(" ")
                    continue
                if dx == 0 and dy == 0:
                    row.append("@")
                    continue
                # live occupants render only when actually within sight —
                # the map may cover more ground than the agent can see, but
                # it must not leak who is standing there
                occupants = [e for e in world.occupants(cell_id)
                             if e.id in visible_ids]
                if occupants:
                    row.append(self.theme.for_entity(occupants[0]).char)
                else:
                    cell = world.get(cell_id)
                    terrain = cell.component("pos").terrain
                    row.append(self.theme.for_terrain(terrain).char)
            rows.append("".join(row))
        return "\n".join(rows)

    # ----------------------------------------------------------------- events
    def _event_visible(self, event: Event, agent_id: str, visible_ids: set[str],
                       previously_visible: frozenset[str] = frozenset()) -> bool:
        if event.action == "__deliver__":
            return False  # arrives as a message, not an event
        if event.actor == agent_id:
            return True
        if event.args.get("to") == agent_id:
            return True
        if event.status in (PROGRESS,):
            return False  # others' footsteps are noise
        touched = event.delta.touched_entities()
        if touched & visible_ids or event.actor in visible_ids:
            return True
        # a despawned entity is gone from the current world, so it can never
        # be in visible_ids — witness its departure if it was in this agent's
        # sight at the last observation (deterministic, per-agent)
        return bool(set(event.delta.despawn) & previously_visible)

    def _event_view(self, event: Event, agent_id: str, visible_ids: set[str]) -> dict[str, Any]:
        view = {
            "t": event.time,
            "actor": event.actor,
            "action": event.action,
            "status": event.status,
        }
        if event.reason:
            view["reason"] = event.reason
        if event.actor == agent_id and event.args:
            view["args"] = dict(event.args)
        return view


def _direction(a: Pos, b: Pos) -> str:
    dx, dy = b.x - a.x, b.y - a.y
    ns = "south" if dy > 0 else ("north" if dy < 0 else "")
    ew = "east" if dx > 0 else ("west" if dx < 0 else "")
    return (ns + ew) or "here"
