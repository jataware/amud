"""Declarative effects.

An effect computes a :class:`Delta` from a context and reports the write-loci
it touches. Loci power contention detection: two actions whose loci overlap
are adjudicated as one group. Declarative effects derive their loci
automatically; a custom :class:`Fx` should declare its own, otherwise it
conservatively locks its actor.

Locus shapes:
    ("state", entity_id, field)          scalar state write
    ("place", entity_id)                 placement / containment change
    ("own", item_id)                     ownership change
    ("rel", src, kind, dst, field)       relation state write
    ("id", entity_id)                    spawn/despawn of the id
"""
from __future__ import annotations

from dataclasses import dataclass, field as dc_field
from typing import Any, Callable

from .ctx import Ctx, MechanicsError
from .delta import Delta, EMPTY_DELTA
from .world import Entity, Relation


Effect = Any  # duck-typed: .delta(ctx) -> Delta, .loci(ctx) -> set[tuple]


def effect_delta(effect: Effect, ctx: Ctx) -> Delta:
    if hasattr(effect, "delta"):
        return effect.delta(ctx)
    return effect(ctx)  # bare callable escape hatch


def effect_loci(effect: Effect, ctx: Ctx) -> set[tuple]:
    if hasattr(effect, "loci"):
        return effect.loci(ctx)
    # Unknown write set: conservatively serialize on the actor.
    return {("state", ctx.actor, "*")}


@dataclass(frozen=True)
class Set:
    ref: str
    fld: str
    value: Any

    def delta(self, ctx: Ctx) -> Delta:
        entity = ctx.entity(self.ref)
        value = ctx.value(self.value)
        if entity.state.get(self.fld) == value:
            return EMPTY_DELTA
        return Delta(set_state=((entity.id, self.fld, value),))

    def loci(self, ctx: Ctx) -> set[tuple]:
        return {("state", ctx.ref(self.ref), self.fld)}


@dataclass(frozen=True)
class Inc:
    ref: str
    fld: str
    amount: Any = 1

    def delta(self, ctx: Ctx) -> Delta:
        amount = ctx.value(self.amount)
        if not amount:
            return EMPTY_DELTA
        return Delta(inc_state=((ctx.ref(self.ref), self.fld, amount),))

    def loci(self, ctx: Ctx) -> set[tuple]:
        return {("state", ctx.ref(self.ref), self.fld)}


@dataclass(frozen=True)
class Clamp:
    ref: str
    fld: str
    low: Any = 0
    high_fld: str | None = None
    high: Any = None

    def delta(self, ctx: Ctx) -> Delta:
        entity = ctx.entity(self.ref)
        current = entity.state.get(self.fld, 0)
        low = ctx.value(self.low)
        high = entity.state.get(self.high_fld) if self.high_fld else ctx.value(self.high)
        clamped = current if low is None else max(low, current)
        if high is not None:
            clamped = min(clamped, high)
        if clamped == current:
            return EMPTY_DELTA
        return Delta(set_state=((entity.id, self.fld, clamped),))

    def loci(self, ctx: Ctx) -> set[tuple]:
        return {("state", ctx.ref(self.ref), self.fld)}


@dataclass(frozen=True)
class SetRel:
    src: str
    kind: str
    dst: str
    fld: str
    value: Any

    def delta(self, ctx: Ctx) -> Delta:
        src, dst = ctx.ref(self.src), ctx.ref(self.dst)
        relation = ctx.world.relation(src, self.kind, dst)
        if relation is None:
            raise MechanicsError(f"no such relation: {src} -{self.kind}-> {dst}")
        value = ctx.value(self.value)
        if relation.state.get(self.fld) == value:
            return EMPTY_DELTA
        return Delta(set_relation_state=((src, self.kind, dst, self.fld, value),))

    def loci(self, ctx: Ctx) -> set[tuple]:
        return {("rel", ctx.ref(self.src), self.kind, ctx.ref(self.dst), self.fld)}


@dataclass(frozen=True)
class AddRel:
    src: str
    kind: str
    dst: str
    props: dict[str, Any] = dc_field(default_factory=dict)

    def delta(self, ctx: Ctx) -> Delta:
        return Delta(add_rel=(Relation(ctx.ref(self.src), self.kind, ctx.ref(self.dst), dict(self.props)),))

    def loci(self, ctx: Ctx) -> set[tuple]:
        return {("rel", ctx.ref(self.src), self.kind, ctx.ref(self.dst), "*")}


@dataclass(frozen=True)
class DelRel:
    src: str
    kind: str
    dst: str

    def delta(self, ctx: Ctx) -> Delta:
        return Delta(del_rel=((ctx.ref(self.src), self.kind, ctx.ref(self.dst)),))

    def loci(self, ctx: Ctx) -> set[tuple]:
        return {("rel", ctx.ref(self.src), self.kind, ctx.ref(self.dst), "*")}


@dataclass(frozen=True)
class PlaceAt:
    """Re-place an entity at a destination (place, vehicle, ...). Clears any
    previous placement and holder."""

    ref: str
    dst: str

    def delta(self, ctx: Ctx) -> Delta:
        entity_id = ctx.ref(self.ref)
        dst = ctx.ref(self.dst)
        removals = [
            (r.src, r.kind, r.dst)
            for r in ctx.world.relations_from(entity_id, "at")
        ]
        holder = ctx.world.holder_of(entity_id)
        if holder is not None:
            removals.append((holder, "holds", entity_id))
        return Delta(
            del_rel=tuple(removals),
            add_rel=(Relation(entity_id, "at", dst),),
        )

    def loci(self, ctx: Ctx) -> set[tuple]:
        return {("place", ctx.ref(self.ref))}


@dataclass(frozen=True)
class Take:
    item: str
    holder: str = "actor"

    def delta(self, ctx: Ctx) -> Delta:
        item_id = ctx.ref(self.item)
        removals = [
            (r.src, r.kind, r.dst)
            for r in ctx.world.relations_from(item_id, "at")
        ]
        old_holder = ctx.world.holder_of(item_id)
        if old_holder is not None:
            removals.append((old_holder, "holds", item_id))
        return Delta(
            del_rel=tuple(removals),
            add_rel=(Relation(ctx.ref(self.holder), "holds", item_id),),
        )

    def loci(self, ctx: Ctx) -> set[tuple]:
        return {("own", ctx.ref(self.item))}


@dataclass(frozen=True)
class Drop:
    item: str
    holder: str = "actor"

    def delta(self, ctx: Ctx) -> Delta:
        item_id = ctx.ref(self.item)
        holder_id = ctx.ref(self.holder)
        place = ctx.world.place_of(holder_id)
        if place is None:
            raise MechanicsError("holder_has_no_place")
        return Delta(
            del_rel=((holder_id, "holds", item_id),),
            add_rel=(Relation(item_id, "at", place),),
        )

    def loci(self, ctx: Ctx) -> set[tuple]:
        return {("own", ctx.ref(self.item))}


@dataclass(frozen=True)
class Transfer:
    """Move ``amount`` of a countable state field between entities."""

    src: str
    dst: str
    fld: Any  # value expression -> field name
    amount: Any

    def delta(self, ctx: Ctx) -> Delta:
        fld = str(ctx.value(self.fld))
        amount = int(ctx.value(self.amount))
        if amount <= 0:
            raise MechanicsError("non_positive_amount")
        return Delta(
            inc_state=(
                (ctx.ref(self.src), fld, -amount),
                (ctx.ref(self.dst), fld, amount),
            )
        )

    def loci(self, ctx: Ctx) -> set[tuple]:
        fld = str(ctx.value(self.fld))
        return {
            ("state", ctx.ref(self.src), fld),
            ("state", ctx.ref(self.dst), fld),
        }


@dataclass(frozen=True)
class Spawn:
    make: Callable[[Ctx], Entity]
    at: str | None = None  # ref; defaults to actor's place

    def delta(self, ctx: Ctx) -> Delta:
        entity = self.make(ctx)
        if entity.id in ctx.world.entities:
            raise MechanicsError(f"entity_exists:{entity.id}")
        place = ctx.ref(self.at) if self.at else ctx.world.place_of(ctx.actor)
        relations = (Relation(entity.id, "at", place),) if place else ()
        return Delta(spawn=(entity,), add_rel=relations)

    def loci(self, ctx: Ctx) -> set[tuple]:
        return {("id", self.make(ctx).id)}


@dataclass(frozen=True)
class Despawn:
    ref: str

    def delta(self, ctx: Ctx) -> Delta:
        return Delta(despawn=(ctx.ref(self.ref),))

    def loci(self, ctx: Ctx) -> set[tuple]:
        return {("id", ctx.ref(self.ref))}


@dataclass(frozen=True)
class Fx:
    """Custom effect escape hatch with explicit loci."""

    fn: Callable[[Ctx], Delta]
    at: Callable[[Ctx], set[tuple]] | tuple | None = None

    def delta(self, ctx: Ctx) -> Delta:
        return self.fn(ctx)

    def loci(self, ctx: Ctx) -> set[tuple]:
        if self.at is None:
            return {("state", ctx.actor, "*")}
        if callable(self.at):
            return set(self.at(ctx))
        return set(self.at)
