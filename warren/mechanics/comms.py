"""Communication: local speech, radio channels, phone contacts.

The comms topology is a scientific knob: who can reach whom, at what latency,
is explicit — colocated speech, shared radio channels (via held radios or a
built-in radio component), or point-to-point contact edges.
"""
from __future__ import annotations

from ..core.actions import ActionSchema, Delivery
from ..core.components import component
from ..core.ctx import Check, Ctx, OK
from ..core.params import EntityParam, StrParam
from ..core.predicates import HasRelation
from ..core.world import Entity, World
from .pack import Pack


@component("radio")
class Radio:
    channel: str


@component("phone")
class Phone:
    pass


def channels_of(world: World, agent_id: str) -> set[str]:
    agent = world.maybe(agent_id)
    if agent is None:
        return set()
    channels = set()
    radio: Radio | None = agent.component("radio")
    if radio is not None:
        channels.add(radio.channel)
    for item in world.held_by(agent_id, component="radio"):
        channels.add(item.component("radio").channel)
    return channels


def _radio_recipients(ctx: Ctx) -> list[str]:
    mine = channels_of(ctx.world, ctx.actor)
    out = []
    for agent in ctx.world.by_kind("agent"):
        if agent.id != ctx.actor and channels_of(ctx.world, agent.id) & mine:
            out.append(agent.id)
    return out


def _has_radio(ctx: Ctx) -> Check:
    if channels_of(ctx.world, ctx.actor):
        return OK
    return Check(False, "no_radio")


def _has_phone(ctx: Ctx) -> Check:
    agent = ctx.actor_entity
    if agent.has("phone") or ctx.world.held_by(ctx.actor, component="phone"):
        return OK
    return Check(False, "no_phone")


def comms_pack(*, say: bool = True, radio: bool = True, phone: bool = False) -> Pack:
    actions: list[ActionSchema] = []
    if say:
        actions.append(ActionSchema(
            name="say",
            params={"body": StrParam(doc="What you say out loud.")},
            delivers=Delivery(to_param="", body_param="body", latency_class="local"),
            lane="voice",
            describe="Say something to everyone at your location.",
        ))
    if radio:
        actions.append(ActionSchema(
            name="radio",
            params={"body": StrParam(doc="Your transmission.")},
            require=[_has_radio],
            delivers=Delivery(to_param="", body_param="body", latency_class="radio",
                              recipients=_radio_recipients),
            lane="voice",
            describe="Broadcast on your radio channel(s).",
        ))
    if phone:
        actions.append(ActionSchema(
            name="call",
            params={
                "to": EntityParam(kind="agent", scope="world",
                                  where=lambda ctx, e: ctx.world.relation(ctx.actor, "contact", e.id) is not None,
                                  doc="A contact of yours."),
                "body": StrParam(doc="Your message."),
            },
            require=[_has_phone, HasRelation("actor", "contact", "$to")],
            delivers=Delivery(to_param="to", body_param="body", latency_class="radio"),
            lane="voice",
            describe="Call one of your contacts.",
        ))
    return Pack("comms", actions=actions)
