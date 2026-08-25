"""Vehicles: capacity-limited boarding, optionally crewed.

Boarding contends on the vehicle's ``onboard`` counter; the kernel's
sequential re-validation admits exactly ``capacity`` boarders no matter how
many try at once. A ``Boardable`` with ``crew_skill`` set has one cab besides
the passenger seats: an agent with that skill boards the cab (setting the
publicly visible ``crewed`` state) instead of taking a seat. Scenario code
decides what a full or crewed vehicle *does* (depart, evacuate, crash) — see
the train evacuation scenario.
"""
from __future__ import annotations

from dataclasses import dataclass

from ..core.actions import ActionSchema, Duration
from ..core.components import component
from ..core.ctx import Check, Ctx, OK
from ..core.delta import Delta
from ..core.effects import Fx, PlaceAt
from ..core.params import EntityParam
from ..core.predicates import Aboard, Colocated, OnFoot, StateFalsy
from .pack import Pack


@component("boardable")
class Boardable:
    capacity: int
    crew_skill: str | None = None


def aboard_agents(world, vehicle_id: str) -> list[str]:
    return [e.id for e in world.occupants(vehicle_id) if e.kind == "agent"]


def _is_crew(world, agent_id: str, vehicle) -> bool:
    skill = vehicle.component("boardable").crew_skill
    return bool(skill) and world.get(agent_id).has_tag(f"skill:{skill}")


def _capacity(vehicle) -> int:
    """Seat count. ``state["capacity"]`` (mutable, observable) wins when the
    scenario mirrors it; otherwise the frozen ``Boardable`` component is the
    source of truth — a scenario that attaches ``Boardable(capacity=n)``
    without mirroring must not get a silently, permanently full vehicle."""
    if "capacity" in vehicle.state:
        return int(vehicle.state["capacity"])
    return int(vehicle.component("boardable").capacity)


@dataclass(frozen=True)
class _HasBerth:
    """Crew need a free cab; passengers need a free seat."""

    def check(self, ctx: Ctx) -> Check:
        vehicle = ctx.entity("$vehicle")
        if _is_crew(ctx.world, ctx.actor, vehicle):
            if vehicle.state.get("crewed"):
                return Check(False, "already_crewed")
            return OK
        if vehicle.state.get("onboard", 0) < _capacity(vehicle):
            return OK
        return Check(False, "full")


def _berth_loci(ctx: Ctx):
    vehicle_id = ctx.ref("$vehicle")
    return {("state", vehicle_id, "onboard"), ("state", vehicle_id, "crewed")}


def _take_berth(ctx: Ctx) -> Delta:
    vehicle = ctx.entity("$vehicle")
    if _is_crew(ctx.world, ctx.actor, vehicle):
        return Delta(set_state=((vehicle.id, "crewed", True),))
    return Delta(inc_state=((vehicle.id, "onboard", 1),))


def _leave_berth(ctx: Ctx) -> Delta:
    vehicle = ctx.entity("$vehicle")
    if _is_crew(ctx.world, ctx.actor, vehicle):
        skill = vehicle.component("boardable").crew_skill
        others = [e for e in ctx.world.occupants(vehicle.id)
                  if e.kind == "agent" and e.id != ctx.actor
                  and e.has_tag(f"skill:{skill}")]
        return Delta(set_state=((vehicle.id, "crewed", bool(others)),))
    return Delta(inc_state=((vehicle.id, "onboard", -1),))


def vehicles_pack(*, board_ms: Duration | int | None = None) -> Pack:
    board = ActionSchema(
        name="board",
        params={"vehicle": EntityParam(comp="boardable", scope="colocated",
                                       doc="A vehicle here with free room.")},
        require=[
            OnFoot(),
            Colocated("$vehicle"),
            StateFalsy("$vehicle", "departed"),
            _HasBerth(),
        ],
        effects=[
            PlaceAt("actor", "$vehicle"),
            Fx(_take_berth, at=_berth_loci),
        ],
        duration=board_ms,
        describe="Board {vehicle}.",
    )
    disembark = ActionSchema(
        name="disembark",
        params={"vehicle": EntityParam(comp="boardable", scope="world",
                                       doc="The vehicle you are aboard.")},
        require=[Aboard("$vehicle"), StateFalsy("$vehicle", "departed")],
        effects=[
            Fx(_step_off, at=lambda ctx: {("place", ctx.actor)}),
            Fx(_leave_berth, at=_berth_loci),
        ],
        describe="Step off {vehicle}.",
    )
    return Pack("vehicles", actions=[board, disembark])


def _step_off(ctx: Ctx) -> Delta:
    from ..core.world import Relation

    vehicle_id = ctx.ref("$vehicle")
    place = ctx.world.place_of(vehicle_id)
    return Delta(
        del_rel=((ctx.actor, "at", vehicle_id),),
        add_rel=(Relation(ctx.actor, "at", place),),
    )
