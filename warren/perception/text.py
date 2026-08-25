"""Observation text renderer.

THIS FORMAT IS A SCIENTIFIC INSTRUMENT. Its wording steers agent behavior, so
it is versioned and pinned by golden tests — change ``OBS_VERSION`` when you
change output, and expect eval results to shift.
"""
from __future__ import annotations

from typing import Any

from ..core.world import Entity

OBS_VERSION = "5"


def _seconds(ms: int) -> str:
    return f"{ms / 1000:g}s"


def _entity_line(view: dict[str, Any]) -> str:
    label = view["name"] if view["name"] != view["id"] else view["id"]
    if view["name"] != view["id"]:
        label = f"{view['name']} [{view['id']}]"
    bits = []
    if view.get("template") and view["template"] != view["kind"]:
        bits.append(view["template"])
    if view.get("held_by"):
        bits.append(f"carried by {view['held_by']}")
    if view.get("aboard"):
        bits.append(f"aboard {view['aboard']}")
    state = view.get("state") or {}
    bits.extend(f"{key} {value}" for key, value in state.items())
    detail = f" ({', '.join(bits)})" if bits else ""
    desc = f" — {view['desc']}" if view.get("desc") else ""
    return f"{label}{detail}{desc}"


def render_text(observation, agent: Entity) -> str:
    lines: list[str] = []
    place = observation.place or {}
    place_label = place.get("name") or place.get("id") or "nowhere"
    who = agent.name if agent.name != agent.id else agent.id
    role = f" ({agent.template})" if agent.template else ""
    aboard = ""
    if observation.aboard:
        aboard = f" aboard {observation.aboard['name']} [{observation.aboard['id']}]"
    lines.append(f"[t={_seconds(observation.time)}] You are {who}{role}{aboard} at {place_label}.")
    you_state = (getattr(observation, "you", None) or {}).get("state") or {}
    if you_state:
        lines.append("Your state: " + "; ".join(
            f"{key} {value}" for key, value in you_state.items()) + ".")
    if place.get("desc"):
        lines.append(place["desc"])
    if observation.reason and observation.reason not in ("start", "heartbeat"):
        lines.append(f"(woken by: {observation.reason})")

    for busy in getattr(observation, "busy", ()) or ():
        doing = busy.get("action", "an action")
        args = busy.get("args") or {}
        detail = f" ({', '.join(f'{k}={v}' for k, v in args.items())})" if args else ""
        lines.append(
            f"You are busy: {doing}{detail}, finishing around t={_seconds(busy['until_ms'])}. "
            f"You can't start another {busy['lane']} action until then."
        )

    pending = [g for g in observation.goals if g["status"] == "pending"]
    if pending:
        lines.append("Goals:")
        for goal in pending:
            deadline = f" (deadline t={_seconds(goal['deadline_ms'])})" if goal.get("deadline_ms") else ""
            progress = ""
            if goal.get("progress"):
                current, target = goal["progress"].get("current"), goal["progress"].get("target")
                if current is not None and target is not None:
                    progress = f" [{current}/{target}]"
            lines.append(f"  - {goal['description'] or goal['id']}{deadline}{progress}")

    if observation.inventory:
        lines.append("You carry: " + "; ".join(_entity_line(v) for v in observation.inventory) + ".")

    here = [v for v in observation.sight if not v.get("held_by")]
    if here:
        lines.append("You see:")
        for view in here:
            suffix = f" @ {view['at']}" if view.get("at") and view["at"] != place.get("id") else ""
            lines.append(f"  - {_entity_line(view)}{suffix}")
        carried = [v for v in observation.sight if v.get("held_by")]
        for view in carried:
            lines.append(f"  - {_entity_line(view)}")
        more = (getattr(observation, "omitted", None) or {}).get("sight", 0)
        if more:
            lines.append(f"  (+{more} more here, not listed)")

    if observation.exits:
        parts = []
        for exit_ in observation.exits:
            label = exit_.get("name") or exit_["to"]
            direction = f", {exit_['dir']}" if exit_.get("dir") else ""
            if exit_["open"]:
                parts.append(f"{label}{direction}")
            else:
                blocker = exit_.get("blocked_by")
                parts.append(f"{label}{direction} — CLOSED{f' by {blocker}' if blocker else ''}")
        lines.append("Exits: " + "; ".join(parts) + ".")

    if observation.minimap:
        lines.append("Map (@ is you):")
        for row in observation.minimap.splitlines():
            lines.append("  " + row)

    if observation.messages:
        lines.append("Messages:")
        dropped = (getattr(observation, "omitted", None) or {}).get("messages", 0)
        if dropped:
            lines.append(f"  ({dropped} older messages dropped)")
        for message in observation.messages:
            lines.append(
                f"  - from {message['from']} (t={_seconds(message['received_at'])}): {message['body']!r}"
            )

    if observation.events:
        lines.append("Recently:")
        clipped = (getattr(observation, "omitted", None) or {}).get("events", 0)
        if clipped:
            lines.append(f"  ({clipped} older events omitted)")
        for event in observation.events:
            actor = "you" if event["actor"] == observation.agent else event["actor"]
            reason = f" ({event['reason']})" if event.get("reason") else ""
            lines.append(f"  - t={_seconds(event['t'])}: {actor} {event['action']} {event['status']}{reason}")

    if observation.tools:
        lines.append("Actions available:")
        for tool in observation.tools:
            lines.append(f"  - {_tool_line(tool)}")
    lines.append("Reply with one action, or wait.")
    return "\n".join(lines)


def _tool_line(tool: dict[str, Any]) -> str:
    params = tool.get("params", {})
    parts = []
    for name, spec in params.items():
        choices = spec.get("choices")
        if choices is not None:
            shown = ", ".join(str(c) for c in choices[:8])
            more = ", ..." if len(choices) > 8 else ""
            parts.append(f"{name} ∈ [{shown}{more}]")
        else:
            parts.append(f"{name}: {spec.get('type', 'string')}")
    signature = f"{tool['action']}({', '.join(parts)})"
    description = f" — {tool['description']}" if tool.get("description") else ""
    return signature + description
