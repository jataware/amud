"""Evaluation context shared by predicates, effects, and params.

References ("refs") name entities relative to an action:

- ``"actor"``      → the acting entity
- ``"$param"``     → the entity id bound to an action argument
- anything else    → a literal entity id

Values accept literals, ``"$param"`` substitutions, ``Val`` objects, or plain
callables ``(ctx) -> value``.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
import random

from .world import Entity, World


class MechanicsError(ValueError):
    """Raised by mechanics when an action is malformed; adjudicates to a
    rejection, never a crash."""


@dataclass(frozen=True)
class Check:
    ok: bool
    reason: str = ""

    def __bool__(self) -> bool:
        return self.ok


OK = Check(True)


def as_check(result: Any, default_reason: str = "requirement_failed") -> Check:
    if isinstance(result, Check):
        return result
    return Check(bool(result), "" if result else default_reason)


@dataclass
class Ctx:
    world: World
    actor: str
    args: dict[str, Any] = field(default_factory=dict)
    time: int = 0
    rng: random.Random = field(default_factory=lambda: random.Random(0))

    @property
    def actor_entity(self) -> Entity:
        return self.world.get(self.actor)

    def ref(self, ref: str) -> str:
        """Resolve a ref to an entity id (which may not exist in the world)."""
        if ref == "actor":
            return self.actor
        if ref.startswith("$"):
            name = ref[1:]
            if name not in self.args:
                raise MechanicsError(f"missing argument: {name!r}")
            return str(self.args[name])
        return ref

    def entity(self, ref: str) -> Entity:
        entity_id = self.ref(ref)
        entity = self.world.maybe(entity_id)
        if entity is None:
            raise MechanicsError(f"no such entity: {entity_id!r} (from ref {ref!r})")
        return entity

    def value(self, value: Any) -> Any:
        if isinstance(value, str) and value.startswith("$"):
            name = value[1:]
            if name not in self.args:
                raise MechanicsError(f"missing argument: {name!r}")
            return self.args[name]
        if isinstance(value, Val):
            return value.eval(self)
        if callable(value):
            return value(self)
        return value


class Val:
    """Base for declarative value expressions."""

    def eval(self, ctx: Ctx) -> Any:  # pragma: no cover - interface
        raise NotImplementedError


@dataclass(frozen=True)
class StateOf(Val):
    ref: str
    fld: str
    default: Any = 0

    def eval(self, ctx: Ctx) -> Any:
        return ctx.entity(self.ref).state.get(self.fld, self.default)


@dataclass(frozen=True)
class CompVal(Val):
    """A field of a component on an entity, e.g. a tool's repair power."""

    ref: str
    comp: str
    fld: str
    default: Any = None

    def eval(self, ctx: Ctx) -> Any:
        instance = ctx.entity(self.ref).component(self.comp)
        if instance is None:
            return self.default
        return getattr(instance, self.fld, self.default)


@dataclass(frozen=True)
class Lit(Val):
    value: Any

    def eval(self, _ctx: Ctx) -> Any:
        return self.value


@dataclass(frozen=True)
class RandInt(Val):
    low: Any
    high: Any

    def eval(self, ctx: Ctx) -> int:
        return ctx.rng.randint(int(ctx.value(self.low)), int(ctx.value(self.high)))
