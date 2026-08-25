"""Requirement predicates.

A requirement is anything callable as ``check(ctx) -> Check``. Plain callables
returning bools work too (wrap with :class:`Pred` for a custom reason).
Rejection reasons are part of the agent-facing API — they are the error
messages an LLM reads — so keep them short, specific, and stable.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from .ctx import Check, Ctx, MechanicsError, OK, as_check


Requirement = Any  # duck-typed: has .check(ctx) or is callable(ctx)


def run_check(requirement: Requirement, ctx: Ctx) -> Check:
    try:
        if hasattr(requirement, "check"):
            return as_check(requirement.check(ctx))
        return as_check(requirement(ctx))
    except MechanicsError as exc:
        return Check(False, str(exc))
    except (KeyError, ValueError) as exc:
        return Check(False, f"{type(exc).__name__}: {exc}")


def check_all(requirements: list[Requirement], ctx: Ctx) -> Check:
    for requirement in requirements:
        result = run_check(requirement, ctx)
        if not result.ok:
            return result
    return OK


@dataclass(frozen=True)
class Pred:
    """Wrap a plain callable with a stable rejection reason."""

    fn: Callable[[Ctx], Any]
    reason: str = "requirement_failed"

    def check(self, ctx: Ctx) -> Check:
        return as_check(self.fn(ctx), self.reason)


@dataclass(frozen=True)
class Colocated:
    a: str
    b: str = "actor"

    def check(self, ctx: Ctx) -> Check:
        left = ctx.world.place_of(ctx.ref(self.a))
        right = ctx.world.place_of(ctx.ref(self.b))
        if left is not None and left == right:
            return OK
        return Check(False, f"not_colocated:{ctx.ref(self.a)}")


@dataclass(frozen=True)
class Holds:
    item: str
    holder: str = "actor"

    def check(self, ctx: Ctx) -> Check:
        item_id = ctx.ref(self.item)
        if ctx.world.holder_of(item_id) == ctx.ref(self.holder):
            return OK
        return Check(False, f"not_holding:{item_id}")


@dataclass(frozen=True)
class HoldsTagged:
    """Holder has at least one item with the tag (e.g. a phone)."""

    tag: str
    holder: str = "actor"

    def check(self, ctx: Ctx) -> Check:
        if ctx.world.held_by(ctx.ref(self.holder), tag=self.tag):
            return OK
        return Check(False, f"missing_item:{self.tag}")


@dataclass(frozen=True)
class Unheld:
    item: str

    def check(self, ctx: Ctx) -> Check:
        holder = ctx.world.holder_of(ctx.ref(self.item))
        if holder is None:
            return OK
        return Check(False, f"already_held_by:{holder}")


@dataclass(frozen=True)
class HasSkill:
    skill: str
    who: str = "actor"

    def check(self, ctx: Ctx) -> Check:
        if ctx.entity(self.who).has_tag(f"skill:{self.skill}"):
            return OK
        return Check(False, f"missing_skill:{self.skill}")


@dataclass(frozen=True)
class HasComponent:
    ref: str
    comp: str

    def check(self, ctx: Ctx) -> Check:
        if ctx.entity(self.ref).has(self.comp):
            return OK
        return Check(False, f"missing_component:{self.comp}")


@dataclass(frozen=True)
class HasTag:
    ref: str
    tag: str

    def check(self, ctx: Ctx) -> Check:
        if ctx.entity(self.ref).has_tag(self.tag):
            return OK
        return Check(False, f"missing_tag:{self.tag}")


@dataclass(frozen=True)
class IsKind:
    ref: str
    kind: str

    def check(self, ctx: Ctx) -> Check:
        if ctx.entity(self.ref).kind == self.kind:
            return OK
        return Check(False, f"wrong_kind:expected_{self.kind}")


@dataclass(frozen=True)
class NotSelf:
    ref: str

    def check(self, ctx: Ctx) -> Check:
        if ctx.ref(self.ref) != ctx.actor:
            return OK
        return Check(False, "cannot_target_self")


@dataclass(frozen=True)
class StateGte:
    ref: str
    fld: str
    amount: Any  # value expression
    default: Any = 0

    def check(self, ctx: Ctx) -> Check:
        current = ctx.entity(self.ref).state.get(self.fld, self.default)
        target = ctx.value(self.amount)
        if current >= target:
            return OK
        return Check(False, f"insufficient:{self.fld}:{current}<{target}")


@dataclass(frozen=True)
class StateBelowField:
    """state[fld] < state[max_fld] — e.g. integrity below max, seats free."""

    ref: str
    fld: str
    max_fld: str

    def check(self, ctx: Ctx) -> Check:
        entity = ctx.entity(self.ref)
        if entity.state.get(self.fld, 0) < entity.state.get(self.max_fld, 0):
            return OK
        return Check(False, f"at_max:{self.fld}")


@dataclass(frozen=True)
class StateTruthy:
    ref: str
    fld: str

    def check(self, ctx: Ctx) -> Check:
        if ctx.entity(self.ref).state.get(self.fld):
            return OK
        return Check(False, f"state_unset:{self.fld}")


@dataclass(frozen=True)
class StateFalsy:
    ref: str
    fld: str

    def check(self, ctx: Ctx) -> Check:
        if not ctx.entity(self.ref).state.get(self.fld):
            return OK
        return Check(False, f"state_set:{self.fld}")


@dataclass(frozen=True)
class HasRelation:
    src: str
    kind: str
    dst: str

    def check(self, ctx: Ctx) -> Check:
        if ctx.world.relation(ctx.ref(self.src), self.kind, ctx.ref(self.dst)) is not None:
            return OK
        return Check(False, f"missing_relation:{self.kind}")


@dataclass(frozen=True)
class RouteOpen:
    """An open route exists from ``src`` place to ``dst`` place. ``src`` may be
    an entity ref (its place is used)."""

    dst: str
    src: str = "actor"

    def check(self, ctx: Ctx) -> Check:
        src_place = ctx.world.place_of(ctx.ref(self.src))
        dst_place = ctx.ref(self.dst)
        if src_place is None:
            return Check(False, "actor_has_no_place")
        route = ctx.world.relation(src_place, "route", dst_place)
        if route is None:
            return Check(False, f"no_route_to:{dst_place}")
        if not route.state.get("open", True):
            blocker = route.state.get("blocked_by", "")
            return Check(False, f"route_closed:{blocker or dst_place}")
        return OK


@dataclass(frozen=True)
class Aboard:
    """Actor is directly placed at (aboard) the target entity."""

    target: str
    who: str = "actor"

    def check(self, ctx: Ctx) -> Check:
        if ctx.world.container_of(ctx.ref(self.who)) == ctx.ref(self.target):
            return OK
        return Check(False, "not_aboard")


@dataclass(frozen=True)
class OnFoot:
    """Actor stands directly at a place — not aboard a vehicle or other
    container. Movement and boarding require it, so occupancy counters can't
    be walked around."""

    who: str = "actor"

    def check(self, ctx: Ctx) -> Check:
        container = ctx.world.container_of(ctx.ref(self.who))
        if container is None:
            return Check(False, "nowhere")
        entity = ctx.world.maybe(container)
        if entity is not None and entity.kind == "place":
            return OK
        return Check(False, f"aboard:{container}")


@dataclass(frozen=True)
class Chance:
    probability: float

    def check(self, ctx: Ctx) -> Check:
        if ctx.rng.random() < self.probability:
            return OK
        return Check(False, "chance_failed")
