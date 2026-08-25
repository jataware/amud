"""Kernel world model: indexes, placement, deltas, serialization."""
import pytest

from warren.core import (
    Delta,
    Entity,
    Relation,
    World,
    component,
    deserialize_world,
    serialize_world,
)


@component("test_widget")
class Widget:
    power: int = 1


def make_world() -> World:
    world = World()
    world.add_entity(Entity("room-a", "place"))
    world.add_entity(Entity("room-b", "place"))
    world.add_entity(Entity("alice", "agent", tags=frozenset({"skill:repair"})))
    world.add_entity(Entity("wrench", "item", components={"test_widget": Widget(power=3)}))
    world.add_entity(Entity("cart", "vehicle"))
    world.add_relation(Relation("room-a", "route", "room-b"))
    world.add_relation(Relation("room-b", "route", "room-a"))
    world.add_relation(Relation("alice", "at", "room-a"))
    world.add_relation(Relation("wrench", "at", "room-a"))
    world.add_relation(Relation("cart", "at", "room-a"))
    return world


def test_place_of_follows_holders_and_vehicles():
    world = make_world()
    assert world.place_of("alice") == "room-a"
    assert world.place_of("room-a") == "room-a"

    # alice picks up the wrench: wrench's place follows alice
    world.apply(Delta(
        del_rel=(("wrench", "at", "room-a"),),
        add_rel=(Relation("alice", "holds", "wrench"),),
    ))
    assert world.holder_of("wrench") == "alice"
    assert world.place_of("wrench") == "room-a"

    # alice boards the cart: her place is still room-a, container is cart
    world.apply(Delta(
        del_rel=(("alice", "at", "room-a"),),
        add_rel=(Relation("alice", "at", "cart"),),
    ))
    assert world.container_of("alice") == "cart"
    assert world.place_of("alice") == "room-a"
    assert world.place_of("wrench") == "room-a"


def test_colocated_and_occupants():
    world = make_world()
    ids = [e.id for e in world.colocated("alice")]
    assert ids == ["cart", "wrench"]
    assert [e.id for e in world.occupants("room-a")] == ["alice", "cart", "wrench"]


def test_indexes_track_spawn_and_despawn():
    world = make_world()
    assert [e.id for e in world.by_kind("agent")] == ["alice"]
    assert [e.id for e in world.with_component("test_widget")] == ["wrench"]

    world.apply(Delta(despawn=("wrench",)))
    assert world.with_component("test_widget") == []
    assert world.maybe("wrench") is None
    # relations to the despawned entity are gone
    assert world.relations_to("wrench") == []

    world.apply(Delta(spawn=(Entity("bot", "agent"),), add_rel=(Relation("bot", "at", "room-b"),)))
    assert [e.id for e in world.by_kind("agent")] == ["alice", "bot"]
    assert world.place_of("bot") == "room-b"


def test_route_open_state_and_adjacency():
    world = make_world()
    assert [r.dst for r in world.adjacent_places("room-a")] == ["room-b"]
    world.apply(Delta(set_relation_state=(("room-a", "route", "room-b", "open", False),)))
    assert world.adjacent_places("room-a") == []
    assert [r.dst for r in world.adjacent_places("room-a", only_open=False)] == ["room-b"]


def test_serialization_round_trip():
    world = make_world()
    world.get("alice").state["hp"] = 7
    payload = serialize_world(world)
    restored = deserialize_world(payload)
    assert restored.get("alice").state["hp"] == 7
    assert restored.get("alice").has_tag("skill:repair")
    assert restored.get("wrench").component("test_widget").power == 3
    assert serialize_world(restored) == payload


def test_duplicate_entity_and_dangling_relation_raise():
    world = make_world()
    with pytest.raises(ValueError):
        world.add_entity(Entity("alice", "agent"))
    with pytest.raises(KeyError):
        world.add_relation(Relation("alice", "at", "nowhere"))


def test_apply_inserts_clones_not_delta_objects():
    """Regression: apply used to insert the delta's own Entity/Relation
    objects, so a later apply mutating them retroactively rewrote the earlier
    delta — and the event log's serialized snapshot with it (replay
    divergence)."""
    world = make_world()
    npc = Entity("npc", "agent", state={"gold": 0})
    rel = Relation("npc", "at", "room-a")
    world.apply(Delta(spawn=(npc,), add_rel=(rel,)))
    world.apply(Delta(inc_state=(("npc", "gold", 5),)))
    world.apply(Delta(set_relation_state=(("npc", "at", "room-a", "crowded", True),)))
    assert world.get("npc").state["gold"] == 5
    assert npc.state["gold"] == 0        # the applied delta stays a snapshot
    assert rel.state == {}


def test_despawn_respawn_same_id_in_one_delta():
    """Regression: the net despawn+spawn pair of one id ('reset in place')
    used to fail preflight with spawn:duplicate_id."""
    world = make_world()
    world.apply(Delta(
        despawn=("wrench",),
        spawn=(Entity("wrench", "item", state={"fresh": True}),),
        add_rel=(Relation("wrench", "at", "room-b"),),
    ))
    wrench = world.get("wrench")
    assert wrench.state == {"fresh": True}
    assert wrench.components == {}       # truly replaced, not the old entity
    assert world.place_of("wrench") == "room-b"


def test_apply_is_atomic_across_failure_shapes():
    """Regression: apply used to mutate operation-by-operation, so a late
    failure left earlier writes committed."""
    import pytest
    from warren.core import Delta, Entity, Relation, World
    from warren.core.world import serialize_world

    def fresh():
        w = World()
        w.add_entity(Entity("a", "agent", state={"x": 0}))
        w.add_entity(Entity("b", "item", state={"y": 1}))
        w.add_relation(Relation("a", "holds", "b"))
        return w

    cases = [
        # duplicate spawn ids within one delta
        Delta(spawn=(Entity("dup", "item"), Entity("dup", "item"))),
        # type failure after a successful write
        Delta(inc_state=(("a", "x", 1), ("a", "x", "bad"))),
        # good state write + missing entity reference
        Delta(set_state=(("a", "x", 5), ("missing", "x", 1))),
        # relation add to a missing endpoint after a state write
        Delta(set_state=(("a", "x", 5),), add_rel=(Relation("a", "at", "nowhere"),)),
        # despawn cascade followed by a bad write
        Delta(despawn=("b",), inc_state=(("a", "x", "bad"),)),
    ]
    for delta in cases:
        world = fresh()
        before = serialize_world(world)
        with pytest.raises(Exception):
            world.apply(delta)
        assert serialize_world(world) == before, delta
