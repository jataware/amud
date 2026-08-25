"""Inventory: carryable items, take/drop/give."""
from __future__ import annotations

from ..core.actions import ActionSchema, Duration
from ..core.components import component
from ..core.effects import Drop, Take
from ..core.params import EntityParam
from ..core.predicates import Colocated, Holds, Unheld
from .pack import Pack


@component("carryable")
class Carryable:
    weight: int = 1


def inventory_pack(
    *,
    take_ms: Duration | int | None = None,
    give: bool = True,
) -> Pack:
    actions = [
        ActionSchema(
            name="take",
            params={"item": EntityParam(comp="carryable", scope="colocated",
                                        doc="A carryable item here.")},
            require=[Unheld("$item")],
            effects=[Take("$item")],
            duration=take_ms,
            describe="Pick up {item}.",
        ),
        ActionSchema(
            name="drop",
            params={"item": EntityParam(scope="held", doc="An item you carry.")},
            effects=[Drop("$item")],
            describe="Put down {item} here.",
        ),
    ]
    if give:
        actions.append(ActionSchema(
            name="give",
            params={
                "item": EntityParam(scope="held", doc="An item you carry."),
                "to": EntityParam(kind="agent", scope="colocated", doc="Someone here."),
            },
            require=[Holds("$item"), Colocated("$to")],
            effects=[Take("$item", holder="$to")],
            describe="Hand {item} to {to}.",
        ))
    return Pack("inventory", actions=actions)
