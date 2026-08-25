"""Countable resources: stockpiles, collecting, depositing.

A *resource* is a scenario-declared countable state field (``medkit``,
``iron_ore``). Declaring the resource names up front is what lets tools
enumerate sensible choices without guessing which state ints are quantities.
"""
from __future__ import annotations

from dataclasses import dataclass

from ..core.actions import ActionSchema, Duration
from ..core.components import component
from ..core.ctx import Check, Ctx, MechanicsError, OK
from ..core.delta import Delta
from ..core.effects import Fx
from ..core.params import ChoiceParam, EntityParam, IntParam
from ..core.world import Entity
from .pack import Pack


@component("stockpile")
class Stockpile:
    """Entity stores countable resources in its state. Empty ``resources``
    means it accepts any declared resource."""

    resources: tuple[str, ...] = ()
    capacity: int | None = None


def _stock(entity: Entity, resource: str) -> int:
    return int(entity.state.get(resource, 0))


def _holds_any(entity: Entity, resources: tuple[str, ...]) -> bool:
    return any(_stock(entity, r) > 0 for r in resources)


def resources_pack(
    resources: list[str],
    *,
    transfer_ms: Duration | int | None = None,
) -> Pack:
    """collect/deposit verbs over the declared resource names."""

    declared = tuple(resources)

    def source_has_stock(ctx: Ctx, entity: Entity) -> bool:
        return entity.has("stockpile") and _holds_any(entity, declared)

    def can_accept(ctx: Ctx, entity: Entity) -> bool:
        return entity.has("stockpile")

    def carried_resources(ctx: Ctx) -> list[str]:
        actor = ctx.actor_entity
        return [r for r in declared if _stock(actor, r) > 0]

    def source_resources(ctx: Ctx) -> list[str]:
        source_id = ctx.args.get("source")
        if source_id is None:
            return list(declared)
        source = ctx.world.maybe(str(source_id))
        if source is None:
            return list(declared)
        return [r for r in declared if _stock(source, r) > 0]

    def do_collect(ctx: Ctx) -> Delta:
        source = ctx.entity("$source")
        resource = str(ctx.value("$resource"))
        available = _stock(source, resource)
        wanted = int(ctx.args.get("amount", available))
        amount = min(wanted, available)
        if amount <= 0:
            raise MechanicsError(f"nothing_to_collect:{resource}")
        return Delta(inc_state=(
            (source.id, resource, -amount),
            (ctx.actor, resource, amount),
        ))

    def collect_loci(ctx: Ctx) -> set[tuple]:
        resource = str(ctx.value("$resource"))
        return {("state", ctx.ref("$source"), resource), ("state", ctx.actor, resource)}

    def check_collect(ctx: Ctx) -> Check:
        source = ctx.entity("$source")
        resource = str(ctx.value("$resource"))
        if resource not in declared:
            return Check(False, f"unknown_resource:{resource}")
        pile: Stockpile = source.component("stockpile")
        if pile.resources and resource not in pile.resources:
            return Check(False, f"not_stored_here:{resource}")
        if _stock(source, resource) <= 0:
            return Check(False, f"empty:{resource}")
        return OK

    def do_deposit(ctx: Ctx) -> Delta:
        target = ctx.entity("$target")
        resource = str(ctx.value("$resource"))
        carried = _stock(ctx.actor_entity, resource)
        wanted = int(ctx.args.get("amount", carried))
        amount = min(wanted, carried)
        if amount <= 0:
            raise MechanicsError(f"nothing_to_deposit:{resource}")
        pile: Stockpile = target.component("stockpile")
        if pile.capacity is not None:
            room = pile.capacity - _stock(target, resource)
            if room <= 0:
                raise MechanicsError(f"stockpile_full:{resource}")
            amount = min(amount, room)
        return Delta(inc_state=(
            (ctx.actor, resource, -amount),
            (target.id, resource, amount),
        ))

    def deposit_loci(ctx: Ctx) -> set[tuple]:
        resource = str(ctx.value("$resource"))
        return {("state", ctx.ref("$target"), resource), ("state", ctx.actor, resource)}

    def check_deposit(ctx: Ctx) -> Check:
        target = ctx.entity("$target")
        resource = str(ctx.value("$resource"))
        if resource not in declared:
            return Check(False, f"unknown_resource:{resource}")
        pile: Stockpile = target.component("stockpile")
        if pile.resources and resource not in pile.resources:
            return Check(False, f"not_accepted_here:{resource}")
        if _stock(ctx.actor_entity, resource) <= 0:
            return Check(False, f"you_carry_no:{resource}")
        return OK

    actions = [
        ActionSchema(
            name="collect",
            params={
                "source": EntityParam(comp="stockpile", scope="colocated",
                                      where=source_has_stock, where_reason="nothing_stored_in",
                                      doc="A stockpile here."),
                "resource": ChoiceParam(options=source_resources),
                "amount": IntParam(low=1, required=False, doc="Default: everything available."),
            },
            require=[check_collect],
            effects=[Fx(do_collect, at=collect_loci)],
            duration=transfer_ms,
            describe="Collect {resource} from {source}.",
        ),
        ActionSchema(
            name="deposit",
            params={
                "target": EntityParam(comp="stockpile", scope="colocated",
                                      where=can_accept, doc="Somewhere to unload."),
                "resource": ChoiceParam(options=carried_resources),
                "amount": IntParam(low=1, required=False, doc="Default: everything you carry."),
            },
            require=[check_deposit],
            effects=[Fx(do_deposit, at=deposit_loci)],
            duration=transfer_ms,
            describe="Deposit {resource} into {target}.",
        ),
    ]
    return Pack("resources", actions=actions)
