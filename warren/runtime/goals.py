"""Mission goals and scoring.

A goal's ``check`` receives the world and returns either a bool or a
``(met, progress_dict)`` pair. Deadlines are in simulated ms.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from ..core.world import World

PENDING = "pending"
COMPLETED = "completed"
FAILED = "failed"


@dataclass
class Goal:
    id: str
    check: Callable[[World], Any]
    description: str = ""
    deadline_ms: int | None = None
    public: bool = True
    weight: float = 1.0
    audience: tuple[str, ...] | None = None  # None = every agent sees it
    scored: bool = True   # False: a private motive that doesn't gate the mission
    status: str = PENDING
    progress: dict[str, Any] = field(default_factory=dict)

    def visible_to(self, agent_id: str) -> bool:
        return self.public and (self.audience is None or agent_id in self.audience)

    def evaluate(self, world: World, time: int) -> None:
        if self.status != PENDING:
            return
        result = self.check(world)
        if isinstance(result, tuple):
            met, progress = result
            self.progress = dict(progress)
        else:
            met = bool(result)
        if met:
            self.status = COMPLETED
        elif self.deadline_ms is not None and time >= self.deadline_ms:
            self.status = FAILED

    def view(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "description": self.description,
            "status": self.status,
            "deadline_ms": self.deadline_ms,
            "progress": dict(self.progress),
            "public": self.public,
            "audience": list(self.audience) if self.audience is not None else None,
            "scored": self.scored,
        }

    def agent_view(self) -> dict[str, Any]:
        """The goal as shown to an agent — no meta-knowledge about who else
        can see it (an audience list would out the saboteur)."""
        view = self.view()
        for key in ("public", "audience", "scored"):
            view.pop(key, None)
        return view


def state_at_least(entity_id: str, fld: str, target: float) -> Callable[[World], Any]:
    def check(world: World):
        entity = world.maybe(entity_id)
        current = entity.state.get(fld, 0) if entity else 0
        return current >= target, {"current": current, "target": target}

    return check


def route_open_between(src: str, dst: str) -> Callable[[World], Any]:
    def check(world: World):
        route = world.relation(src, "route", dst)
        is_open = bool(route) and route.state.get("open", True)
        return is_open, {"current": "open" if is_open else "closed", "target": "open"}

    return check


def mission_status(goals: list[Goal]) -> str:
    scored = [goal for goal in goals if goal.scored]
    if not scored:
        return "running"
    if all(goal.status == COMPLETED for goal in scored):
        return "completed"
    if any(goal.status == FAILED for goal in scored):
        return "failed"
    return "running"


def mission_score(goals: list[Goal]) -> float:
    scored = [goal for goal in goals if goal.scored]
    if not scored:
        return 0.0
    total = sum(goal.weight for goal in scored)
    won = sum(goal.weight for goal in scored if goal.status == COMPLETED)
    return won / total if total else 0.0
