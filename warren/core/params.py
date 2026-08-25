"""Typed action parameters — the unified binding layer.

A param spec is the single source of truth for three things:

1. **validation** of a submitted argument (``validate``),
2. **enumeration** of candidate bindings for observations (``domain``),
3. the **tool schema** shown to LLM agents (``schema``).

``domain`` returns ``None`` for free-form params (numbers, text); finite
domains return deterministic sorted candidate lists. Enumeration is always
capped — observations must stay bounded no matter the world size.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from .ctx import Check, Ctx, OK
from .world import Entity


@dataclass(frozen=True)
class Param:
    doc: str = ""
    required: bool = True

    def domain(self, ctx: Ctx) -> list[Any] | None:  # pragma: no cover - interface
        return None

    def validate(self, ctx: Ctx, value: Any) -> Check:  # pragma: no cover
        return OK

    def parse(self, value: Any) -> Any:
        """Normalize a validated value to its canonical runtime type. Called
        only after ``validate`` succeeds; effects see the parsed value."""
        return value

    def schema(self) -> dict[str, Any]:  # pragma: no cover
        return {"type": "string"}


def _entity_matches(
    entity: Entity,
    *,
    kind: str | None,
    comp: str | None,
    tag: str | None,
    template: str | None,
) -> bool:
    if kind is not None and entity.kind != kind:
        return False
    if comp is not None and not entity.has(comp):
        return False
    if tag is not None and not entity.has_tag(tag):
        return False
    if template is not None and entity.template != template:
        return False
    return True


@dataclass(frozen=True)
class EntityParam(Param):
    """An entity argument, scoped to what the actor can plausibly reach.

    scopes:
        "colocated"  entities at the actor's place / aboard the same container
        "held"       items in the actor's inventory
        "here"       colocated ∪ held ∪ the place itself
        "world"      any entity (validation only checks filters)
    """

    kind: str | None = None
    comp: str | None = None
    tag: str | None = None
    template: str | None = None
    scope: str = "colocated"
    include_self: bool = False
    where: Callable[[Ctx, Entity], bool] | None = None
    where_reason: str = ""  # rejection reason when `where` filters a target out

    def _candidates(self, ctx: Ctx) -> list[Entity]:
        world = ctx.world
        if self.scope == "held":
            pool = world.held_by(ctx.actor)
        elif self.scope == "colocated":
            pool = self._visible_here(ctx)
        elif self.scope == "here":
            pool = self._visible_here(ctx) + world.held_by(ctx.actor)
            place = world.place_of(ctx.actor)
            if place is not None:
                pool.append(world.get(place))
        elif self.scope == "world":
            if self.comp is not None:
                pool = world.with_component(self.comp)
            elif self.kind is not None:
                pool = world.by_kind(self.kind)
            else:
                pool = [world.entities[eid] for eid in sorted(world.entities)]
        else:
            raise ValueError(f"unknown EntityParam scope: {self.scope!r}")
        return pool

    def _visible_here(self, ctx: Ctx) -> list[Entity]:
        """Colocated entities plus items visibly in their hands — being held
        keeps a thing perceivable; requirements decide reachability."""
        nearby = ctx.world.colocated(ctx.actor)
        held = [
            item
            for entity in nearby
            for item in ctx.world.held_by(entity.id)
        ]
        return nearby + held

    def domain(self, ctx: Ctx) -> list[str] | None:
        if self.scope == "world" and self.kind is None and self.comp is None:
            return None  # unbounded; validate-only
        out = []
        for entity in self._candidates(ctx):
            if not self.include_self and entity.id == ctx.actor:
                continue
            if not _entity_matches(
                entity, kind=self.kind, comp=self.comp, tag=self.tag, template=self.template
            ):
                continue
            if self.where is not None and not self.where(ctx, entity):
                continue
            out.append(entity.id)
        return sorted(set(out))

    def validate(self, ctx: Ctx, value: Any) -> Check:
        entity = ctx.world.maybe(str(value))
        if entity is None:
            return Check(False, f"no_such_entity:{value}")
        if not self.include_self and entity.id == ctx.actor:
            return Check(False, "cannot_target_self")
        if not _entity_matches(
            entity, kind=self.kind, comp=self.comp, tag=self.tag, template=self.template
        ):
            wanted = self.comp or self.kind or self.tag or self.template
            return Check(False, f"wrong_target:{value}:not_{wanted}")
        if self.where is not None and not self.where(ctx, entity):
            return Check(False, f"{self.where_reason or 'invalid_target'}:{value}")
        if self.scope == "held" and ctx.world.holder_of(entity.id) != ctx.actor:
            return Check(False, f"not_holding:{value}")
        if self.scope in ("colocated", "here"):
            domain = self.domain(ctx)
            if domain is not None and entity.id not in domain:
                return Check(False, f"not_here:{value}")
        return OK

    def schema(self) -> dict[str, Any]:
        out: dict[str, Any] = {"type": "string", "x-entity": True}
        if self.kind:
            out["x-kind"] = self.kind
        if self.comp:
            out["x-component"] = self.comp
        if self.doc:
            out["description"] = self.doc
        return out


@dataclass(frozen=True)
class PlaceParam(Param):
    """A place argument.

    scopes:
        "adjacent"  places one open route away from the actor
        "any"       any place id (free-form; existence checked)
    Subclasses in ``warren.space`` add pathfinding-aware scopes.
    """

    scope: str = "adjacent"
    only_open: bool = True

    def domain(self, ctx: Ctx) -> list[str] | None:
        if self.scope == "any":
            return None
        place = ctx.world.place_of(ctx.actor)
        if place is None:
            return []
        routes = ctx.world.adjacent_places(place, only_open=self.only_open)
        return sorted(route.dst for route in routes)

    def validate(self, ctx: Ctx, value: Any) -> Check:
        entity = ctx.world.maybe(str(value))
        if entity is None or entity.kind != "place":
            return Check(False, f"no_such_place:{value}")
        if self.scope == "adjacent":
            domain = self.domain(ctx) or []
            if entity.id not in domain:
                place = ctx.world.place_of(ctx.actor)
                route = ctx.world.relation(place, "route", entity.id) if place else None
                if route is not None and not route.state.get("open", True):
                    blocker = route.state.get("blocked_by", "")
                    return Check(False, f"route_closed:{blocker or entity.id}")
                return Check(False, f"not_adjacent:{value}")
        return OK

    def schema(self) -> dict[str, Any]:
        out: dict[str, Any] = {"type": "string", "x-place": True}
        if self.doc:
            out["description"] = self.doc
        return out


@dataclass(frozen=True)
class ChoiceParam(Param):
    options: Any = ()  # sequence | callable(ctx) -> sequence

    def _options(self, ctx: Ctx) -> list[Any]:
        options = self.options(ctx) if callable(self.options) else self.options
        return list(options)

    def domain(self, ctx: Ctx) -> list[Any] | None:
        return self._options(ctx)

    def validate(self, ctx: Ctx, value: Any) -> Check:
        if value in self._options(ctx):
            return OK
        return Check(False, f"invalid_choice:{value}")

    def schema(self) -> dict[str, Any]:
        out: dict[str, Any] = {"type": "string"}
        if not callable(self.options):
            out["enum"] = list(self.options)
        if self.doc:
            out["description"] = self.doc
        return out


@dataclass(frozen=True)
class IntParam(Param):
    low: int | None = None
    high: int | None = None

    def domain(self, ctx: Ctx) -> None:
        return None

    def validate(self, ctx: Ctx, value: Any) -> Check:
        if isinstance(value, bool):
            return Check(False, f"not_an_integer:{value}")
        try:
            number = int(value)
        except (TypeError, ValueError):
            return Check(False, f"not_an_integer:{value}")
        if isinstance(value, float) and value != number:
            return Check(False, f"not_an_integer:{value}")
        if self.low is not None and number < self.low:
            return Check(False, f"below_minimum:{self.low}")
        if self.high is not None and number > self.high:
            return Check(False, f"above_maximum:{self.high}")
        return OK

    def parse(self, value: Any) -> int:
        return int(value)

    def schema(self) -> dict[str, Any]:
        out: dict[str, Any] = {"type": "integer"}
        if self.low is not None:
            out["minimum"] = self.low
        if self.high is not None:
            out["maximum"] = self.high
        if self.doc:
            out["description"] = self.doc
        return out


@dataclass(frozen=True)
class StrParam(Param):
    max_len: int = 2000

    def domain(self, ctx: Ctx) -> None:
        return None

    def validate(self, ctx: Ctx, value: Any) -> Check:
        if not isinstance(value, str):
            return Check(False, "not_a_string")
        if len(value) > self.max_len:
            return Check(False, f"too_long:max_{self.max_len}")
        return OK

    def schema(self) -> dict[str, Any]:
        out: dict[str, Any] = {"type": "string", "maxLength": self.max_len}
        if self.doc:
            out["description"] = self.doc
        return out
