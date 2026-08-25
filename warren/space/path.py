"""Pathfinding and range queries over the place graph.

All functions work on route relations alone, so they apply equally to room
graphs and grid lattices. Coordinate lookups (minimaps, sight radius on grids)
use the ``Pos`` component; cell geometry is static after build, so coordinate
indexes are cached per world.
"""
from __future__ import annotations

from heapq import heappop, heappush
from weakref import WeakKeyDictionary

from ..core.world import World
from .grid import Pos

_COORD_CACHE: "WeakKeyDictionary[World, dict]" = WeakKeyDictionary()
_REACH_CACHE: "WeakKeyDictionary[World, tuple[int, dict[str, frozenset[str]]]]" = WeakKeyDictionary()


def reachable(world: World, src: str, dst: str) -> bool:
    """Directed connectivity via open routes. Routes are directed — a one-way
    ``a -> b`` must never validate ``b -> a`` — so this walks real edges,
    cached against ``world.topology_rev`` (bumped whenever a route is added,
    removed, opened, or closed).

    The cache is keyed by *destination* and holds the reverse-BFS basin: the
    set of places that can reach ``dst`` over open routes. Queries cluster on
    a few dozen destinations (the POIs that affordance enumeration offers to
    every agent) while sources are as numerous as moving agents, so
    dst-keying amortizes to one traversal per POI per topology change —
    independent of population. Agrees with ``find_path`` by construction:
    both respect edge direction and openness."""
    if src == dst:
        return True
    cached = _REACH_CACHE.get(world)
    if cached is None or cached[0] != world.topology_rev:
        cached = (world.topology_rev, {})
        _REACH_CACHE[world] = cached
    basin = cached[1].get(dst)
    if basin is None:
        seen = {dst}
        stack = [dst]
        while stack:
            here = stack.pop()
            for route in world.relations_to(here, "route"):
                if route.state.get("open", True) and route.src not in seen:
                    seen.add(route.src)
                    stack.append(route.src)
        basin = frozenset(seen)
        cached[1][dst] = basin
    return src in basin


def find_path(
    world: World,
    src: str,
    dst: str,
    *,
    only_open: bool = True,
    max_cost: int | None = None,
) -> list[str] | None:
    """Cheapest route from src to dst (Dijkstra). Returns the place sequence
    including both endpoints, or None."""
    if src == dst:
        return [src]
    best: dict[str, int] = {src: 0}
    back: dict[str, str] = {}
    frontier: list[tuple[int, str]] = [(0, src)]
    while frontier:
        cost, here = heappop(frontier)
        if here == dst:
            path = [dst]
            while path[-1] != src:
                path.append(back[path[-1]])
            return list(reversed(path))
        if cost > best.get(here, cost):
            continue
        for route in world.adjacent_places(here, only_open=only_open):
            step = int(route.props.get("cost", 1))
            total = cost + step
            if max_cost is not None and total > max_cost:
                continue
            if total < best.get(route.dst, total + 1):
                best[route.dst] = total
                back[route.dst] = here
                heappush(frontier, (total, route.dst))
    return None


def places_within(world: World, origin: str, hops: int, *, only_open: bool = True) -> list[str]:
    """Places within N route hops of origin (BFS), origin included."""
    seen = {origin}
    frontier = [origin]
    for _ in range(hops):
        nxt = []
        for here in frontier:
            for route in world.adjacent_places(here, only_open=only_open):
                if route.dst not in seen:
                    seen.add(route.dst)
                    nxt.append(route.dst)
        frontier = nxt
    return sorted(seen)


def coord_index(world: World, space: str) -> dict[tuple[int, int], str]:
    """(x, y) -> place id for one space. Cached: cells are static after build."""
    spaces = _COORD_CACHE.get(world)
    if spaces is None:
        spaces = {}
        _COORD_CACHE[world] = spaces
    index = spaces.get(space)
    if index is None:
        index = {}
        for entity in world.with_component("pos"):
            pos: Pos = entity.component("pos")
            if pos.space == space:
                index[(pos.x, pos.y)] = entity.id
        spaces[space] = index
    return index


def pos_of(world: World, place_id: str) -> Pos | None:
    entity = world.maybe(place_id)
    if entity is None:
        return None
    return entity.component("pos")


def cells_in_radius(world: World, place_id: str, radius: int) -> list[str]:
    """Grid cells within Chebyshev radius of a cell, same space, including it.
    Ordered by distance from the origin — own cell first, then ring by ring,
    lexicographic within a ring — so downstream truncation (sight budgets)
    drops the *farthest* entities, never the ones at the observer's feet.
    Falls back to route-hop radius for non-tile places, same ordering."""
    pos = pos_of(world, place_id)
    if pos is None or not pos.tile:
        # BFS rings: origin, then 1 hop out, then 2, ... (sorted within a ring)
        out = [place_id]
        seen = {place_id}
        frontier = [place_id]
        for _ in range(radius):
            ring = []
            for here in frontier:
                for route in world.adjacent_places(here):
                    if route.dst not in seen:
                        seen.add(route.dst)
                        ring.append(route.dst)
            ring.sort()
            out.extend(ring)
            frontier = ring
        return out
    index = coord_index(world, pos.space)
    out = []
    for ring in range(radius + 1):
        members = []
        for dy in range(-ring, ring + 1):
            for dx in range(-ring, ring + 1):
                if max(abs(dx), abs(dy)) != ring:
                    continue
                cell = index.get((pos.x + dx, pos.y + dy))
                if cell is not None:
                    members.append(cell)
        members.sort()
        out.extend(members)
    return out
