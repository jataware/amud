"""Movement actions.

``move``     one hop to an adjacent open place (fine control on grids).
``move_to``  macro-movement: pathfind once, then walk hop-by-hop as a durative
             plan. Each hop re-checks that its route is still open, emits a
             progress event (the viewer animates these), and the whole walk
             costs the agent a single decision — never one LLM inference per
             tile.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..core.actions import ActionSchema, Duration, Plan, PlanStep
from ..core.ctx import Check, Ctx, OK
from weakref import WeakKeyDictionary

from ..core.effects import PlaceAt
from ..core.params import PlaceParam
from ..core.predicates import OnFoot, Requirement, RouteOpen, run_check
from .path import find_path, reachable
from .grid import Pos

# destination candidates (poi-tagged cells + rooms) are static outside of
# rare place spawns, but enumerated on every wake of every agent — cache the
# list per world, invalidated by place count
_POI_CACHE: "WeakKeyDictionary" = WeakKeyDictionary()


def _poi_places(world) -> list[str]:
    # invalidation check must be O(1): by_kind() sorts the whole id set, which
    # at theater scale is tens of thousands of places per call. Place count
    # alone is unsound (a same-count despawn+spawn would serve stale ids), so
    # the key also folds in topology_rev — bumped whenever a route is added,
    # removed, opened, or closed, which covers any place spawn/despawn that
    # can matter for movement (a place with no route changes is unreachable).
    # Runtime poi *tag* edits are not delta-expressible and stay out of scope.
    key = (len(world._by_kind.get("place", ())), world.topology_rev)
    cached = _POI_CACHE.get(world)
    if cached is not None and cached[0] == key:
        return cached[1]
    pois = [
        entity.id for entity in world.by_kind("place")
        if entity.has_tag("poi") or (entity.has("pos") and not entity.component("pos").tile)
    ]
    _POI_CACHE[world] = (key, pois)
    return pois


@dataclass(frozen=True)
class _AllOf:
    parts: tuple

    def check(self, ctx: Ctx) -> Check:
        for part in self.parts:
            result = run_check(part, ctx)
            if not result.ok:
                return result
        return OK


@dataclass(frozen=True)
class ReachablePlace(PlaceParam):
    """Destination for macro-movement.

    Enumerated choices are kept small and meaningful: points of interest
    (rooms, ``poi``-tagged cells) plus adjacent cells. Any reachable place id
    validates, so agents may still target coordinates explicitly.
    """

    scope: str = "reachable"
    max_cost: int | None = None

    def _can_reach(self, ctx: Ctx, here: str, dst: str) -> bool:
        # connectivity is cached; only a cost cap needs the actual search
        if self.max_cost is None:
            return reachable(ctx.world, here, dst)
        return find_path(ctx.world, here, dst, max_cost=self.max_cost) is not None

    def domain(self, ctx: Ctx) -> list[str] | None:
        here = ctx.world.place_of(ctx.actor)
        if here is None:
            return []
        pois = [
            place_id for place_id in _poi_places(ctx.world)
            if place_id != here and self._can_reach(ctx, here, place_id)
        ]
        adjacent = [route.dst for route in ctx.world.adjacent_places(here)]
        return sorted(set(pois) | set(adjacent))

    def validate(self, ctx: Ctx, value: Any) -> Check:
        entity = ctx.world.maybe(str(value))
        if entity is None or entity.kind != "place":
            return Check(False, f"no_such_place:{value}")
        here = ctx.world.place_of(ctx.actor)
        if here is None:
            return Check(False, "actor_has_no_place")
        if entity.id == here:
            return Check(False, "already_there")
        if not self._can_reach(ctx, here, entity.id):
            return Check(False, f"unreachable:{value}")
        return OK


def move_action(*, duration: Duration | int | None = None, name: str = "move") -> ActionSchema:
    return ActionSchema(
        name=name,
        params={"to": PlaceParam(scope="adjacent", doc="An adjacent, open place.")},
        require=[OnFoot(), RouteOpen("$to")],
        effects=[PlaceAt("actor", "$to")],
        duration=duration,
        describe="Step to an adjacent place.",
    )


def move_to_action(
    *,
    hop_ms: Duration | int = 800,
    max_cost: int | None = None,
    hop_guard: Requirement | None = None,
    name: str = "move_to",
) -> ActionSchema:
    """``hop_guard`` is re-checked before every hop in addition to the route
    being open — e.g. ``not_in_battle`` so a fight stops a walker mid-path."""

    def build_plan(ctx: Ctx) -> Plan | None:
        here = ctx.world.place_of(ctx.actor)
        dest = ctx.ref("$dest")
        path = find_path(ctx.world, here, dest, max_cost=max_cost) if here else None
        if not path or len(path) < 2:
            return None
        steps = []
        for prev, nxt in zip(path, path[1:]):
            hop = hop_ms.sample(ctx.rng) if isinstance(hop_ms, Duration) else int(hop_ms)
            hop *= _hop_cost(ctx, prev, nxt)
            guard = RouteOpen(nxt, src="actor")
            if hop_guard is not None:
                guard = _AllOf((hop_guard, guard))
            steps.append(PlanStep(
                delay_ms=hop,
                effects=(PlaceAt("actor", nxt),),
                guard=guard,
                label=f"arrived:{nxt}" if nxt == dest else f"passed:{nxt}",
            ))
        return Plan(tuple(steps))

    def _hop_cost(ctx: Ctx, prev: str, nxt: str) -> int:
        route = ctx.world.relation(prev, "route", nxt)
        return int(route.props.get("cost", 1)) if route else 1

    return ActionSchema(
        name=name,
        params={"dest": ReachablePlace(max_cost=max_cost, doc="Anywhere reachable; walks the whole way.")},
        require=[OnFoot()],
        plan=build_plan,
        describe="Walk to a place, however far.",
    )
