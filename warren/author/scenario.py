"""Scenario authoring micro-DSL.

A scenario file is a ``build_scenario(seed, **params) -> Scenario`` function
that assembles a :class:`ScenarioDef`: spaces, entities, mechanics packs,
custom actions, processes, goals, perception, theme, and runtime policy.
``build()`` validates everything with teaching error messages — scenario
authors (human or coding agent) should learn the fix from the exception alone.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Sequence

from ..core.actions import ActionSchema, Duration
from ..core.components import component_name
from ..core.params import Param
from ..core.world import Entity, PLACE, Relation, World
from ..mechanics.pack import Pack
from ..perception.observation import Perception, PerceptionSpec
from ..perception.theme import Glyph, Theme
from ..runtime.goals import Goal
from ..runtime.policies import EventDriven, Policy
from ..runtime.processes import Process
from ..runtime.simulation import Runner, RuntimeConfig, Simulation


class ScenarioError(ValueError):
    """Raised at build time with an actionable message."""


@dataclass
class Scenario:
    """A built, validated scenario: everything a Simulation needs."""

    name: str
    desc: str
    world: World
    schemas: dict[str, ActionSchema]
    agent_ids: list[str]
    processes: list[Process]
    goals: list[Goal]
    perception: PerceptionSpec
    theme: Theme
    policy: Policy
    config: RuntimeConfig
    npc_ids: list[str] = field(default_factory=list)
    meta: dict[str, Any] = field(default_factory=dict)
    briefs: dict[str, str] = field(default_factory=dict)

    def simulation(self, *, seed: int = 0, runners: dict[str, Runner] | None = None) -> Simulation:
        """Create an independent run. The scenario is a run *factory*: each
        simulation gets a clone of the genesis world and a fresh policy, so
        multiple runs (seeds, crews, policies) never bleed into each other.
        Read post-run state from ``sim.world`` — ``scenario.world`` stays
        pristine genesis."""
        import copy

        sim = Simulation(
            self.world.clone(),
            copy.deepcopy(self.schemas),
            self.agent_ids + self.npc_ids,
            seed=seed,
            policy=copy.deepcopy(self.policy),
            config=copy.deepcopy(self.config),
            processes=list(self.processes),
            goals=[Goal(g.id, g.check, g.description, g.deadline_ms, g.public,
                        g.weight, g.audience, g.scored)
                   for g in self.goals],
            observer=Perception(self.perception, copy.deepcopy(self.theme)),
            name=self.name,
        )
        if runners:
            sim.attach_all(runners)
        return sim


class ScenarioDef:
    def __init__(self, name: str, *, desc: str = ""):
        self.name = name
        self.desc = desc
        self.world = World()
        self._schemas: dict[str, ActionSchema] = {}
        self._agent_ids: list[str] = []
        self._npc_ids: list[str] = []
        self._processes: list[Process] = []
        self._goals: list[Goal] = []
        self._perception = PerceptionSpec()
        self._glyphs: dict[str, Glyph] = {}
        self._policy: Policy = EventDriven()
        self._config = RuntimeConfig()
        self._on_build: list[Callable[[World], None]] = []
        self._pending_at: list[tuple[str, str]] = []
        self._pending_holds: list[tuple[str, str]] = []
        self._meta: dict[str, Any] = {}
        self._briefs: dict[str, str] = {}

    # ------------------------------------------------------------- spaces
    def space(self, *spaces) -> "ScenarioDef":
        for space in spaces:
            space.compile(self.world)
        return self

    # ------------------------------------------------------------ entities
    def entity(
        self,
        entity_id: str,
        kind: str,
        *,
        template: str = "",
        name: str = "",
        desc: str = "",
        skills: Sequence[str] = (),
        tags: Sequence[str] = (),
        components: Sequence[Any] = (),
        state: dict[str, Any] | None = None,
        at: str | None = None,
        holds: Sequence[str] = (),
    ) -> "ScenarioDef":
        all_tags = set(tags) | {f"skill:{skill}" for skill in skills}
        comp_map: dict[str, Any] = {}
        for instance in components:
            comp_map[component_name(instance)] = instance
        try:
            self.world.add_entity(Entity(
                entity_id, kind, template=template, name=name or entity_id, desc=desc,
                tags=frozenset(all_tags), components=comp_map, state=dict(state or {}),
            ))
        except ValueError as exc:
            raise ScenarioError(
                f"{self.name}: duplicate entity id {entity_id!r}. Every entity needs a "
                f"unique id; rename one of them."
            ) from exc
        if at is not None:
            self._pending_at.append((entity_id, at))
        for item in holds:
            self._pending_holds.append((entity_id, item))
        return self

    def agent(self, entity_id: str, *, npc: bool = False, **kwargs) -> "ScenarioDef":
        self.entity(entity_id, "agent", **kwargs)
        (self._npc_ids if npc else self._agent_ids).append(entity_id)
        return self

    def item(self, entity_id: str, **kwargs) -> "ScenarioDef":
        return self.entity(entity_id, "item", **kwargs)

    def fixture(self, entity_id: str, **kwargs) -> "ScenarioDef":
        return self.entity(entity_id, "fixture", **kwargs)

    def vehicle(self, entity_id: str, **kwargs) -> "ScenarioDef":
        return self.entity(entity_id, "vehicle", **kwargs)

    def place(self, entity_id: str, **kwargs) -> "ScenarioDef":
        return self.entity(entity_id, PLACE, **kwargs)

    def relation(self, src: str, kind: str, dst: str, **props) -> "ScenarioDef":
        try:
            self.world.add_relation(Relation(src, kind, dst, dict(props)))
        except KeyError as exc:
            raise ScenarioError(
                f"{self.name}: relation {src} -{kind}-> {dst} references an entity that "
                f"doesn't exist yet. Define both entities before relating them."
            ) from exc
        return self

    # ----------------------------------------------------------- mechanics
    def use(self, *packs: Pack) -> "ScenarioDef":
        for pack in packs:
            for schema in pack.actions:
                if schema.name in self._schemas:
                    raise ScenarioError(
                        f"{self.name}: action {schema.name!r} from pack {pack.name!r} "
                        f"collides with an existing action. Use action(schema, replace=True) "
                        f"to override deliberately."
                    )
                self._schemas[schema.name] = schema
            self._processes.extend(pack.processes)
            self._glyphs.update(pack.glyphs)
            if pack.on_build is not None:
                self._on_build.append(pack.on_build)
        return self

    def action(self, schema: ActionSchema, *, replace: bool = False) -> "ScenarioDef":
        if schema.name in self._schemas and not replace:
            raise ScenarioError(
                f"{self.name}: action {schema.name!r} already defined. Pass replace=True "
                f"to override it."
            )
        self._schemas[schema.name] = schema
        return self

    def process(self, process: Process) -> "ScenarioDef":
        self._processes.append(process)
        return self

    def brief(self, audience: str, text: str) -> "ScenarioDef":
        """Role text delivered in the protocol briefing. ``audience`` is an
        agent id, a template name, or "*" for everyone."""
        self._briefs[audience] = text
        return self

    def goal(self, goal_id: str, check, description: str = "", *,
             deadline_ms: int | None = None, public: bool = True, weight: float = 1.0,
             audience: list[str] | tuple[str, ...] | None = None,
             scored: bool = True) -> "ScenarioDef":
        self._goals.append(Goal(goal_id, check, description,
                                deadline_ms=deadline_ms, public=public, weight=weight,
                                audience=tuple(audience) if audience is not None else None,
                                scored=scored))
        return self

    # ------------------------------------------------------- presentation
    def perception(self, spec: PerceptionSpec) -> "ScenarioDef":
        self._perception = spec
        return self

    def theme(self, glyphs: dict[str, Glyph]) -> "ScenarioDef":
        self._glyphs.update(glyphs)
        return self

    def skin(self, ref: str) -> "ScenarioDef":
        """Attach a viewer skin pack by name (a directory under
        scenarios/skins/) or path. Purely presentational: the ref rides in
        the trace header and the exporter inlines the pack; simulation and
        agent observations are untouched."""
        self._meta["skin"] = str(ref)
        return self

    def policy(self, policy: Policy) -> "ScenarioDef":
        self._policy = policy
        return self

    def config(self, config: RuntimeConfig) -> "ScenarioDef":
        self._config = config
        return self

    def meta(self, **kwargs) -> "ScenarioDef":
        self._meta.update(kwargs)
        return self

    # ---------------------------------------------------------------- build
    def build(self) -> Scenario:
        self._resolve_placements()
        for hook in self._on_build:
            hook(self.world)
        self._validate()
        return Scenario(
            name=self.name,
            desc=self.desc,
            world=self.world,
            schemas=dict(self._schemas),
            agent_ids=list(self._agent_ids),
            npc_ids=list(self._npc_ids),
            processes=list(self._processes),
            goals=list(self._goals),
            perception=self._perception,
            theme=Theme(self._glyphs),
            policy=self._policy,
            config=self._config,
            meta=dict(self._meta),
            briefs=dict(self._briefs),
        )

    def _resolve_placements(self) -> None:
        for entity_id, target in self._pending_at:
            if target not in self.world.entities:
                raise ScenarioError(
                    f"{self.name}: {entity_id!r} is placed at {target!r}, which doesn't "
                    f"exist. Did a space compile it under a different id (grid cells are "
                    f"'space:x,y')?"
                )
            self.world.add_relation(Relation(entity_id, "at", target))
        for holder, item in self._pending_holds:
            if item not in self.world.entities:
                raise ScenarioError(
                    f"{self.name}: {holder!r} holds {item!r}, which doesn't exist. Define "
                    f"the item first."
                )
            self.world.add_relation(Relation(holder, "holds", item))

    def _validate(self) -> None:
        if not self._agent_ids and not self._npc_ids:
            raise ScenarioError(f"{self.name}: no agents declared; nothing will ever act.")
        for agent_id in self._agent_ids + self._npc_ids:
            if self.world.place_of(agent_id) is None:
                raise ScenarioError(
                    f"{self.name}: agent {agent_id!r} has no place. Give it at=... or a "
                    f"holds-chain that ends somewhere."
                )
        for name, schema in self._schemas.items():
            for param_name, spec in schema.params.items():
                if not isinstance(spec, Param):
                    raise ScenarioError(
                        f"{self.name}: action {name!r} param {param_name!r} is "
                        f"{type(spec).__name__}, not a Param. Use EntityParam/PlaceParam/"
                        f"ChoiceParam/IntParam/StrParam."
                    )
        for fixture in self.world.with_component("blocks"):
            blocks = fixture.component("blocks")
            for src, dst in blocks.routes:
                if self.world.relation(src, "route", dst) is None:
                    raise ScenarioError(
                        f"{self.name}: {fixture.id!r} blocks route {src!r} -> {dst!r}, "
                        f"but no such route exists. Check the space edges."
                    )
        for key, glyph in self._glyphs.items():
            if len(glyph.char) != 1:
                raise ScenarioError(
                    f"{self.name}: theme glyph {key!r} char must be exactly one character "
                    f"(got {glyph.char!r}); it is used in the text minimap grid."
                )
        for goal in self._goals:
            if not callable(goal.check):
                raise ScenarioError(
                    f"{self.name}: goal {goal.id!r} check must be callable(world); use "
                    f"helpers like state_at_least(...)."
                )
