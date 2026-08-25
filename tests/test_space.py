"""Grid compilation, pathfinding, macro-movement."""
import pytest

from warren.core import Entity, Relation, World
from warren.runtime import Act, Simulation
from warren.space import (
    GridSpace,
    Room,
    RoomSpace,
    Terrain,
    cells_in_radius,
    find_path,
    link,
    move_action,
    move_to_action,
    places_within,
)

GRASS = Terrain("grass")
WALL = Terrain("wall", walkable=False)
MUD = Terrain("mud", cost=3)


def grid_world():
    world = World()
    grid = GridSpace("field", rows=[
        ".....",
        ".###.",
        ".m...",
        ".....",
    ], legend={".": GRASS, "#": WALL, "m": MUD})
    grid.compile(world)
    world.add_entity(Entity("ann", "agent"))
    world.add_relation(Relation("ann", "at", "field:0,0"))
    return world, grid


def test_grid_compiles_cells_and_routes():
    world, grid = grid_world()
    assert world.maybe("field:1,1") is not None      # wall cell exists...
    assert world.adjacent_places("field:1,1") == []  # ...but has no routes
    assert {r.dst for r in world.adjacent_places("field:1,0")} == {"field:0,0", "field:2,0"}


def test_ragged_rows_and_unknown_chars_error_loudly():
    with pytest.raises(ValueError, match="same width"):
        GridSpace("bad", rows=["..", "..."], legend={".": GRASS})
    with pytest.raises(ValueError, match="missing from legend"):
        GridSpace("bad", rows=["..x"], legend={".": GRASS})


def test_pathfinding_routes_around_walls_and_prefers_cheap_terrain():
    world, _grid = grid_world()
    path = find_path(world, "field:0,0", "field:4,2")
    assert path is not None
    assert "field:2,1" not in path  # walls avoided
    # mud at (1,2) costs 3; the cheap path goes around it
    path2 = find_path(world, "field:0,1", "field:2,2")
    assert "field:1,2" not in path2


def test_radius_queries():
    world, _grid = grid_world()
    near = cells_in_radius(world, "field:0,0", 1)
    assert set(near) == {"field:0,0", "field:1,0", "field:0,1", "field:1,1"}
    hops = places_within(world, "field:0,0", 1)
    assert set(hops) == {"field:0,0", "field:1,0", "field:0,1"}  # wall not routed


def test_room_space_and_link():
    world = World()
    rooms = RoomSpace("town", rooms=(
        Room("inn", (0, 0), name="The Inn"),
        Room("gate", (2, 0)),
    ), edges=(("inn", "gate"),))
    rooms.compile(world)
    grid = GridSpace("wilds", rows=["..."], legend={".": GRASS})
    grid.compile(world)
    link(world, "gate", "wilds:0,0")
    assert find_path(world, "inn", "wilds:2,0") == ["inn", "gate", "wilds:0,0", "wilds:1,0", "wilds:2,0"]


def test_move_to_walks_hop_by_hop_with_progress_events():
    world, _grid = grid_world()
    schemas = {"move_to": move_to_action(hop_ms=400)}
    sim = Simulation(world, schemas, ["ann"], seed=0)
    sim.attach("ann", lambda obs: Act("move_to", {"dest": "field:4,3"})
               if world.place_of("ann") == "field:0,0" else None)
    sim.run(until_ms=60_000)
    assert world.place_of("ann") == "field:4,3"
    progress = [e for e in sim.engine.events if e.action == "move_to" and e.status == "progress"]
    done = [e for e in sim.engine.events if e.action == "move_to" and e.status == "accepted"]
    assert len(progress) >= 5              # started + intermediate hops
    assert len(done) == 1
    assert done[0].reason == "arrived:field:4,3"
    # one decision, many hops: exactly one wake decided an action
    acted = [e for e in sim.engine.events if e.status == "progress" and e.reason == "started"]
    assert len(acted) == 1


def test_move_to_aborts_when_route_closes_midway():
    world, _grid = grid_world()
    schemas = {"move_to": move_to_action(hop_ms=1_000)}
    sim = Simulation(world, schemas, ["ann"], seed=0)
    submitted = []

    def runner(obs):
        if not submitted:
            submitted.append(True)
            return Act("move_to", {"dest": "field:4,0"})
        return None

    sim.attach("ann", runner)
    # close the road ahead after she starts walking (at 1500ms she's at 1,0)
    from warren.core import Delta
    from warren.runtime import Process
    sim.processes.append(Process("collapse", every_ms=1_500, fn=lambda w, t, r: Delta(
        set_relation_state=(
            ("field:2,0", "route", "field:3,0", "open", False),
            ("field:2,0", "route", "field:3,0", "blocked_by", "rockslide"),
        ),
    ) if t == 1_500 else None))
    sim._push(1_500, 0, "process", {"name": "collapse"})
    sim.run(until_ms=30_000)
    aborted = [e for e in sim.engine.events if e.action == "move_to" and e.status == "aborted"]
    assert aborted and aborted[0].reason.startswith("route_closed")
    assert world.place_of("ann") == "field:2,0"  # stopped at the break


def test_move_to_tool_offers_pois_not_every_cell():
    world, _grid = grid_world()
    world.get("field:4,3").tags = frozenset({"poi"})
    world.get("field:4,3").name = "old well"
    schemas = {"move_to": move_to_action(), "move": move_action()}
    from warren.core import tools_for
    tools = {t["action"]: t for t in tools_for(schemas, world, "ann")}
    choices = tools["move_to"]["params"]["dest"]["choices"]
    assert "field:4,3" in choices            # the poi
    assert "field:1,0" in choices            # adjacent cells
    assert "field:3,2" not in choices        # arbitrary distant cell not enumerated
    # but an explicit distant target still validates through submission
    from warren.core import Action, Engine
    engine = Engine(world, schemas, seed=0)
    events = engine.step([Action("ann", "move", {"to": "field:1,0"})])
    assert events[0].status == "accepted"


def test_reachability_is_directed_and_cache_invalidates():
    """Regression: the reachability cache treated routes as undirected, so a
    one-way a->b offered and validated b->a, which move_to then rejected
    with no_plan."""
    from warren.core import Delta, Entity, Relation, World
    from warren.space.path import find_path, reachable

    world = World()
    for pid in ("a", "b"):
        world.add_entity(Entity(pid, "place"))
    world.add_relation(Relation("a", "route", "b"))  # one way

    assert reachable(world, "a", "b") is True
    assert reachable(world, "b", "a") is False
    # enumeration and pathfinding agree
    assert (find_path(world, "b", "a") is not None) == reachable(world, "b", "a")

    # invalidation: closing the route
    world.apply(Delta(set_relation_state=(("a", "route", "b", "open", False),)))
    assert reachable(world, "a", "b") is False
    world.apply(Delta(set_relation_state=(("a", "route", "b", "open", True),)))
    assert reachable(world, "a", "b") is True
    # invalidation: adding the reverse edge
    world.add_relation(Relation("b", "route", "a"))
    assert reachable(world, "b", "a") is True
    # invalidation: removing it again
    world.remove_relation("b", "route", "a")
    assert reachable(world, "b", "a") is False
    # invalidation: despawning the destination
    world.apply(Delta(despawn=("b",)))
    assert reachable(world, "a", "b") is False
