"""Space compilers: lattices and room graphs, compiled to plain places.

The kernel is graph-native; a *space* is authoring sugar plus geometry. Every
compiled place carries a ``Pos`` component — grids get ``tile=True`` cells with
terrain, room maps get free-placed nodes — which is all the viewer and the
minimap need. Nothing else in the system privileges geometry.

Grid maps are authored as ASCII art:

    grid = GridSpace("route_1", rows=[
        "###T#",
        "#..t#",
        "#.@.#",
    ], legend={
        "#": None,                      # hole: no cell
        ".": Terrain("grass"),
        "t": Terrain("tall_grass", cost=2),
        "T": Terrain("tree", walkable=False),
        "@": Terrain("path"),
    })
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable

from ..core.components import component
from ..core.world import Entity, PLACE, Relation, World


@component("pos")
class Pos:
    space: str
    x: int
    y: int
    terrain: str = ""
    tile: bool = True


@dataclass(frozen=True)
class Terrain:
    name: str
    walkable: bool = True
    cost: int = 1


@dataclass(frozen=True)
class GridSpace:
    name: str
    rows: tuple[str, ...]
    legend: dict[str, Terrain | None] = field(default_factory=dict)
    diagonal: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "rows", tuple(self.rows))
        widths = {len(row) for row in self.rows}
        if len(widths) > 1:
            raise ValueError(f"grid {self.name!r}: all rows must be the same width, got {sorted(widths)}")
        unknown = {ch for row in self.rows for ch in row} - set(self.legend)
        if unknown:
            raise ValueError(
                f"grid {self.name!r}: characters {sorted(unknown)} missing from legend"
            )

    @property
    def width(self) -> int:
        return len(self.rows[0]) if self.rows else 0

    @property
    def height(self) -> int:
        return len(self.rows)

    def terrain_at(self, x: int, y: int) -> Terrain | None:
        if not (0 <= x < self.width and 0 <= y < self.height):
            return None
        return self.legend[self.rows[y][x]]

    def cell_id(self, x: int, y: int) -> str:
        return f"{self.name}:{x},{y}"

    def cells(self) -> Iterable[tuple[int, int, Terrain]]:
        for y in range(self.height):
            for x in range(self.width):
                terrain = self.terrain_at(x, y)
                if terrain is not None:
                    yield x, y, terrain

    def compile(self, world: World) -> None:
        for x, y, terrain in self.cells():
            world.add_entity(Entity(
                self.cell_id(x, y),
                PLACE,
                template="cell",
                name=self.cell_id(x, y),
                components={"pos": Pos(self.name, x, y, terrain.name, True)},
            ))
        neighbors = [(1, 0), (0, 1)]
        if self.diagonal:
            neighbors += [(1, 1), (1, -1)]
        for x, y, terrain in self.cells():
            if not terrain.walkable:
                continue
            for dx, dy in neighbors:
                other = self.terrain_at(x + dx, y + dy)
                if other is None or not other.walkable:
                    continue
                a, b = self.cell_id(x, y), self.cell_id(x + dx, y + dy)
                world.add_relation(Relation(a, "route", b, {"cost": max(terrain.cost, other.cost)}))
                world.add_relation(Relation(b, "route", a, {"cost": max(terrain.cost, other.cost)}))


@dataclass(frozen=True)
class Room:
    id: str
    xy: tuple[int, int]
    name: str = ""
    desc: str = ""
    tags: frozenset[str] = frozenset({"poi"})


@dataclass(frozen=True)
class RoomSpace:
    """Named places with hand-declared map coordinates (for the viewer) and
    explicit edges. The classic MUD room graph."""

    name: str
    rooms: tuple[Room, ...]
    edges: tuple[tuple[str, str], ...] = ()
    bidirectional: bool = True

    def __post_init__(self) -> None:
        object.__setattr__(self, "rooms", tuple(self.rooms))
        object.__setattr__(self, "edges", tuple(self.edges))
        ids = {room.id for room in self.rooms}
        for src, dst in self.edges:
            missing = {src, dst} - ids
            if missing:
                raise ValueError(f"room space {self.name!r}: edge {src}->{dst} references "
                                 f"unknown rooms {sorted(missing)}")

    def compile(self, world: World) -> None:
        for room in self.rooms:
            world.add_entity(Entity(
                room.id,
                PLACE,
                template="room",
                name=room.name or room.id,
                desc=room.desc,
                tags=room.tags,
                components={"pos": Pos(self.name, room.xy[0], room.xy[1], "", False)},
            ))
        for src, dst in self.edges:
            world.add_relation(Relation(src, "route", dst))
            if self.bidirectional:
                world.add_relation(Relation(dst, "route", src))


def link(world: World, a: str, b: str, *, bidirectional: bool = True, cost: int = 1) -> None:
    """Connect two compiled places (e.g. a room to a grid cell)."""
    world.add_relation(Relation(a, "route", b, {"cost": cost}))
    if bidirectional:
        world.add_relation(Relation(b, "route", a, {"cost": cost}))
