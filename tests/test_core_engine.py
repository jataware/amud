"""Adjudication: validation, contention, resolvers, determinism."""
from warren.core import (
    Action,
    ActionSchema,
    Colocated,
    Contest,
    Ctx,
    Engine,
    Entity,
    EntityParam,
    Inc,
    IntParam,
    PlaceAt,
    PlaceParam,
    Relation,
    StateGte,
    StateOf,
    Take,
    Transfer,
    Unheld,
    World,
)


def build_world():
    world = World()
    for place in ("north", "south"):
        world.add_entity(Entity(place, "place"))
    world.add_relation(Relation("north", "route", "south"))
    world.add_relation(Relation("south", "route", "north"))
    for agent in ("ann", "bob", "cyn"):
        world.add_entity(Entity(agent, "agent", state={"strength": 1}))
        world.add_relation(Relation(agent, "at", "north"))
    world.add_entity(Entity("gem", "item", tags=frozenset({"loot"})))
    world.add_relation(Relation("gem", "at", "north"))
    world.add_entity(Entity("well", "fixture", state={"water": 3}))
    world.add_relation(Relation("well", "at", "north"))
    return world


def take_schema():
    return ActionSchema(
        name="take",
        params={"item": EntityParam(kind="item", scope="colocated")},
        require=[Unheld("$item")],
        effects=[Take("$item")],
    )


def move_schema():
    return ActionSchema(
        name="move",
        params={"to": PlaceParam(scope="adjacent")},
        effects=[PlaceAt("actor", "$to")],
    )


def draw_schema():
    return ActionSchema(
        name="draw",
        params={"amount": IntParam(low=1)},
        require=[Colocated("well"), StateGte("well", "water", "$amount")],
        effects=[Transfer("well", "actor", "water", "$amount")],
    )


def test_two_takers_one_gem_sequential_contention():
    world = build_world()
    engine = Engine(world, {"take": take_schema()}, seed=1)
    events = engine.step(
        [Action("bob", "take", {"item": "gem"}), Action("ann", "take", {"item": "gem"})],
        time=100,
    )
    by_actor = {e.actor: e for e in events}
    # deterministic actor order: ann wins, bob rejected with a teaching reason
    assert by_actor["ann"].status == "accepted"
    assert by_actor["bob"].status == "rejected"
    assert by_actor["bob"].reason == "already_held_by:ann"
    assert world.holder_of("gem") == "ann"


def test_resource_depletion_rejects_late_contender():
    world = build_world()
    engine = Engine(world, {"draw": draw_schema()}, seed=0)
    events = engine.step(
        [Action("ann", "draw", {"amount": 2}), Action("bob", "draw", {"amount": 2})],
        time=0,
    )
    statuses = {e.actor: (e.status, e.reason) for e in events}
    assert statuses["ann"][0] == "accepted"
    assert statuses["bob"][0] == "rejected"
    assert statuses["bob"][1].startswith("insufficient:water")
    assert world.get("well").state["water"] == 1
    assert world.get("ann").state["water"] == 2


def test_param_validation_rejections_before_requirements():
    world = build_world()
    engine = Engine(world, {"take": take_schema(), "move": move_schema()}, seed=0)
    events = engine.step(
        [
            Action("ann", "take", {"item": "well"}),        # wrong kind
            Action("bob", "take", {}),                      # missing arg
            Action("cyn", "move", {"to": "atlantis"}),      # nonexistent place
        ]
    )
    reasons = {e.actor: e.reason for e in events}
    assert reasons["ann"] == "item:wrong_target:well:not_item"
    assert reasons["bob"] == "missing_arg:item"
    assert reasons["cyn"] == "to:no_such_place:atlantis"
    assert all(e.status == "rejected" for e in events)


def test_contest_resolver_picks_highest_score():
    world = build_world()
    world.get("bob").state["strength"] = 5
    schema = ActionSchema(
        name="claim",
        params={"item": EntityParam(kind="item", scope="colocated")},
        require=[Unheld("$item")],
        effects=[Take("$item")],
        resolver=Contest(score=StateOf("actor", "strength")),
    )
    engine = Engine(world, {"claim": schema}, seed=3)
    events = engine.step(
        [Action("ann", "claim", {"item": "gem"}), Action("bob", "claim", {"item": "gem"})]
    )
    by_actor = {e.actor: e for e in events}
    assert by_actor["bob"].status == "accepted"
    assert by_actor["ann"].reason == "lost_contest"
    assert world.holder_of("gem") == "bob"


def test_independent_actions_do_not_contend():
    world = build_world()
    engine = Engine(world, {"move": move_schema(), "take": take_schema()}, seed=0)
    events = engine.step(
        [Action("ann", "move", {"to": "south"}), Action("bob", "take", {"item": "gem"})]
    )
    assert all(e.status == "accepted" for e in events)
    assert world.place_of("ann") == "south"
    assert world.holder_of("gem") == "bob"


def test_determinism_same_seed_same_events():
    def run(seed):
        world = build_world()
        engine = Engine(world, {"take": take_schema(), "draw": draw_schema()}, seed=seed)
        events = []
        events += engine.step([Action("ann", "take", {"item": "gem"}),
                               Action("bob", "draw", {"amount": 1})], time=0)
        events += engine.step([Action("cyn", "draw", {"amount": 2})], time=500)
        return [(e.seq, e.actor, e.action, e.status, e.reason) for e in events]

    assert run(7) == run(7)


def test_duplicate_actor_in_batch_rejected():
    world = build_world()
    engine = Engine(world, {"take": take_schema()}, seed=0)
    events = engine.step(
        [Action("ann", "take", {"item": "gem"}), Action("ann", "take", {"item": "gem"})]
    )
    assert [e.status for e in events] == ["rejected", "accepted"] or \
           [e.status for e in events] == ["accepted", "rejected"]
    reasons = [e.reason for e in events if e.status == "rejected"]
    assert reasons == ["duplicate_actor"]


def test_unexpected_effect_exception_rejects_instead_of_crashing():
    """Regression: Inc on a string state field raised TypeError out of
    Engine.step, killing the whole run; World.apply restores the world, so
    the engine can adjudicate it to an honest rejection."""
    world = build_world()
    world.get("ann").state["label"] = "hello"
    schema = ActionSchema(name="bump", effects=[Inc("actor", "label", 1)])
    engine = Engine(world, {"bump": schema}, seed=0)
    events = engine.step([Action("ann", "bump")], time=0)
    assert [(e.status, e.reason) for e in events] == \
        [("rejected", "effect_error:TypeError")]
    assert world.get("ann").state["label"] == "hello"


def test_despawn_respawn_action_succeeds_and_replays():
    """Regression: canonicalize dropped the despawn of a despawn-then-respawn
    sequence but kept the spawn, so the net delta failed preflight with
    spawn:duplicate_id — rejecting a valid 'reset entity in place' action."""
    from warren.core import Despawn, Spawn
    from warren.core.events import deserialize_delta, serialize_delta
    from warren.core.world import serialize_world

    world = build_world()
    world.get("gem").state["charge"] = 1
    schema = ActionSchema(
        name="reset",
        effects=[Despawn("gem"),
                 Spawn(lambda ctx: Entity("gem", "item", state={"charge": 5}),
                       at="north")],
    )
    replica = world.clone()
    engine = Engine(world, {"reset": schema}, seed=0)
    events = engine.step([Action("ann", "reset")], time=0)
    assert [(e.status, e.reason) for e in events] == [("accepted", "")]
    assert world.get("gem").state == {"charge": 5}
    # the logged delta replays to the same state, JSON round trip included
    replica.apply(deserialize_delta(serialize_delta(events[0].delta)))
    assert serialize_world(replica) == serialize_world(world)


def test_wildcard_locus_groups_with_field_loci():
    """Regression: the Fx default locus ("state", actor, "*") matched nothing
    (loci compared by exact equality), so 'conservatively locks its actor' was
    a no-op and resolver cohorts missed loci-less writers of contested
    fields."""
    from warren.core import Delta, Fx, Set, StateGte
    from warren.core.engine import _contention_groups

    # unit: a trailing "*" subsumes same-prefix field loci; exact "*" token
    # matches (the production pack's shared lock) and unrelated loci intact
    fx_a = (None, None, None, {("state", "a1", "*")})
    set_a = (None, None, None, {("state", "a1", "hp")})
    set_b = (None, None, None, {("state", "b1", "hp")})
    fx_a2 = (None, None, None, {("state", "a1", "*")})
    groups = _contention_groups([fx_a, set_a, set_b, fx_a2])
    assert sorted(len(g) for g in groups) == [1, 3]

    # behavior: ann's loci-less Fx joins the group where bob's Contest smite
    # writes ann.hp, so it re-validates after the resolver lands hp=0
    world = build_world()
    world.get("ann").state["hp"] = 10
    world.get("bob").state["strength"] = 9
    smite = ActionSchema(
        name="smite",
        params={"target": EntityParam(kind="agent", scope="colocated")},
        effects=[Set("$target", "hp", 0)],
        resolver=Contest(score=StateOf("actor", "strength")),
    )
    meditate = ActionSchema(
        name="meditate",
        require=[StateGte("actor", "hp", 1)],
        effects=[Fx(lambda ctx: Delta(set_state=((ctx.actor, "focus", 1),)))],
    )
    engine = Engine(world, {"smite": smite, "meditate": meditate}, seed=0)
    events = engine.step(
        [Action("ann", "meditate"), Action("bob", "smite", {"target": "ann"})],
        time=0,
    )
    by_actor = {e.actor: e for e in events}
    assert by_actor["bob"].status == "accepted"
    assert by_actor["ann"].status == "rejected"
    assert "focus" not in world.get("ann").state
