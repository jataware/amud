"""Damage, blockers, and repair.

A ``Blocks`` component ties a damageable fixture to the routes it closes while
its integrity is below a threshold. Route openness lives in route relation
state — pathfinding, movement, exits, and the viewer all read the same fact.
``sync_blocks`` recomputes it after any integrity change; the authoring layer
runs it once at build so the genesis world starts consistent.
"""
from __future__ import annotations

from ..core.actions import ActionSchema, Duration
from ..core.components import component
from ..core.ctx import CompVal, Ctx
from ..core.delta import Delta, merge_all
from ..core.effects import Clamp, Fx, Inc
from ..core.params import EntityParam
from ..core.predicates import Colocated, HasSkill, Holds, StateBelowField
from ..core.world import World
from .pack import Pack


@component("damageable")
class Damageable:
    fld: str = "integrity"
    max_fld: str = "max_integrity"


@component("blocks")
class Blocks:
    routes: tuple[tuple[str, str], ...]
    fld: str = "integrity"
    min: int = 1
    both_ways: bool = True


@component("repair_tool")
class RepairTool:
    power: int = 1
    skill: str = ""  # required skill, if any


def blocks_delta(world: World, fixture_id: str) -> Delta:
    """Recompute open/blocked_by on every route a fixture governs."""
    fixture = world.maybe(fixture_id)
    if fixture is None:
        return Delta()
    blocks: Blocks | None = fixture.component("blocks")
    if blocks is None:
        return Delta()
    broken = int(fixture.state.get(blocks.fld, 0)) < blocks.min
    updates = []
    pairs = list(blocks.routes)
    if blocks.both_ways:
        pairs += [(dst, src) for src, dst in blocks.routes]
    for src, dst in pairs:
        route = world.relation(src, "route", dst)
        if route is None:
            continue
        want_open = not broken
        if route.state.get("open", True) != want_open:
            updates.append((src, "route", dst, "open", want_open))
        want_by = fixture_id if broken else ""
        if route.state.get("blocked_by", "") != want_by:
            updates.append((src, "route", dst, "blocked_by", want_by))
    return Delta(set_relation_state=tuple(updates))


def sync_blocks(world: World) -> None:
    """Apply blocker state to routes in place (build-time fix-up)."""
    for fixture in world.with_component("blocks"):
        delta = blocks_delta(world, fixture.id)
        if not delta.is_empty():
            world.apply(delta)


def sync_blocks_fx(target_ref: str) -> Fx:
    """Effect: after changing integrity, re-derive the routes it governs."""
    return Fx(
        lambda ctx: blocks_delta(ctx.world, ctx.ref(target_ref)),
        at=lambda ctx: {("blocks", ctx.ref(target_ref))},
    )


def damage_pack(*, repair_ms: Duration | int | None = None) -> Pack:
    repair = ActionSchema(
        name="repair",
        params={
            "item": EntityParam(comp="repair_tool", scope="held", doc="A repair tool you hold."),
            "target": EntityParam(comp="damageable", scope="colocated", doc="Something damaged here."),
        },
        require=[
            Holds("$item"),
            Colocated("$target"),
            _tool_skill_ok,
            StateBelowField("$target", "integrity", "max_integrity"),
        ],
        effects=[
            Inc("$target", "integrity", CompVal("$item", "repair_tool", "power", default=1)),
            Clamp("$target", "integrity", high_fld="max_integrity"),
            sync_blocks_fx("$target"),
        ],
        duration=repair_ms,
        describe="Repair {target} with {item}.",
    )
    return Pack("damage", actions=[repair], on_build=sync_blocks)


def _tool_skill_ok(ctx: Ctx):
    from ..core.ctx import Check, OK

    tool = ctx.entity("$item")
    needed = tool.component("repair_tool").skill
    if not needed or ctx.actor_entity.has_tag(f"skill:{needed}"):
        return OK
    return Check(False, f"missing_skill:{needed}")
