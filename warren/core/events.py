"""Append-only event log.

An event records one adjudicated outcome: who tried what, whether it was
accepted, and the exact delta applied. The log is the canonical run artifact —
replay = fold(deltas over genesis); traces, scoring, and the viewer all read
events.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .delta import Delta, EMPTY_DELTA
from .world import (
    Relation,
    deserialize_entity,
    deserialize_relation,
    serialize_entity,
    serialize_relation,
)

# Event statuses
ACCEPTED = "accepted"
REJECTED = "rejected"
PROGRESS = "progress"    # a durative plan step landed
ABORTED = "aborted"      # a durative plan's guard failed mid-flight
SYSTEM = "system"        # process ticks, deliveries, scenario dynamics


@dataclass(frozen=True)
class Event:
    seq: int
    time: int
    actor: str
    action: str
    status: str
    reason: str = ""
    args: dict[str, Any] = field(default_factory=dict)
    delta: Delta = EMPTY_DELTA


def serialize_delta(delta: Delta) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if delta.set_state:
        out["set"] = [list(op) for op in delta.set_state]
    if delta.inc_state:
        out["inc"] = [list(op) for op in delta.inc_state]
    if delta.set_relation_state:
        out["rset"] = [list(op) for op in delta.set_relation_state]
    if delta.add_rel:
        out["rel+"] = [serialize_relation(r) for r in delta.add_rel]
    if delta.del_rel:
        out["rel-"] = [list(op) for op in delta.del_rel]
    if delta.spawn:
        out["spawn"] = [serialize_entity(e) for e in delta.spawn]
    if delta.despawn:
        out["despawn"] = list(delta.despawn)
    return out


def deserialize_delta(payload: dict[str, Any]) -> Delta:
    return Delta(
        set_state=tuple(tuple(op) for op in payload.get("set", ())),
        inc_state=tuple(tuple(op) for op in payload.get("inc", ())),
        set_relation_state=tuple(tuple(op) for op in payload.get("rset", ())),
        add_rel=tuple(deserialize_relation(r) for r in payload.get("rel+", ())),
        del_rel=tuple(tuple(op) for op in payload.get("rel-", ())),
        spawn=tuple(deserialize_entity(e) for e in payload.get("spawn", ())),
        despawn=tuple(payload.get("despawn", ())),
    )


def serialize_event(event: Event) -> dict[str, Any]:
    return {
        "seq": event.seq,
        "t": event.time,
        "actor": event.actor,
        "action": event.action,
        "status": event.status,
        "reason": event.reason,
        "args": dict(event.args),
        "delta": serialize_delta(event.delta),
    }


def deserialize_event(payload: dict[str, Any]) -> Event:
    return Event(
        payload["seq"],
        payload["t"],
        payload["actor"],
        payload["action"],
        payload["status"],
        payload.get("reason", ""),
        dict(payload.get("args", {})),
        deserialize_delta(payload.get("delta", {})),
    )
