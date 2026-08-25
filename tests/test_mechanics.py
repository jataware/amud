"""Mechanics packs: inventory, resources, comms, damage/blockers, vehicles,
production, encounters."""
from warren.core import Action, Engine, Entity, Relation, World
from warren.mechanics import (
    Blocks,
    Boardable,
    Carryable,
    Combatant,
    Damageable,
    Producer,
    Radio,
    RepairTool,
    ResourceNode,
    Stockpile,
    comms_pack,
    damage_pack,
    encounters_pack,
    inventory_pack,
    production_pack,
    resources_pack,
    sync_blocks,
    vehicles_pack,
    CraftRecipe,
    ProduceRecipe,
)
from warren.mechanics.production import _auto_produce_fn  # noqa: F401  (used via pack)
from warren.runtime import Act, Simulation


def flat_world():
    world = World()
    for place in ("west", "mid", "east"):
        world.add_entity(Entity(place, "place"))
    world.add_relation(Relation("west", "route", "mid"))
    world.add_relation(Relation("mid", "route", "west"))
    world.add_relation(Relation("mid", "route", "east"))
    world.add_relation(Relation("east", "route", "mid"))
    return world


def engine_for(world, *packs, seed=0):
    schemas = {}
    for pack in packs:
        for action in pack.actions:
            schemas[action.name] = action
        if pack.on_build:
            pack.on_build(world)
    return Engine(world, schemas, seed=seed)


def test_inventory_take_give_drop():
    world = flat_world()
    for agent in ("ann", "bob"):
        world.add_entity(Entity(agent, "agent"))
        world.add_relation(Relation(agent, "at", "mid"))
    world.add_entity(Entity("kit", "item", components={"carryable": Carryable()}))
    world.add_relation(Relation("kit", "at", "mid"))
    engine = engine_for(world, inventory_pack())

    assert engine.step([Action("ann", "take", {"item": "kit"})])[0].status == "accepted"
    assert world.holder_of("kit") == "ann"
    assert engine.step([Action("ann", "give", {"item": "kit", "to": "bob"})])[0].status == "accepted"
    assert world.holder_of("kit") == "bob"
    assert engine.step([Action("bob", "drop", {"item": "kit"})])[0].status == "accepted"
    assert world.holder_of("kit") is None
    assert world.place_of("kit") == "mid"


def test_resources_collect_deposit_with_capacity():
    world = flat_world()
    world.add_entity(Entity("ann", "agent"))
    world.add_relation(Relation("ann", "at", "mid"))
    world.add_entity(Entity("cache", "fixture", components={"stockpile": Stockpile(("medkit",))},
                            state={"medkit": 3}))
    world.add_relation(Relation("cache", "at", "mid"))
    world.add_entity(Entity("clinic", "fixture",
                            components={"stockpile": Stockpile(("medkit",), capacity=2)}))
    world.add_relation(Relation("clinic", "at", "mid"))
    engine = engine_for(world, resources_pack(["medkit"]))

    # wrong resource name teaches (before the cache is drained)
    events = engine.step([Action("ann", "collect", {"source": "cache", "resource": "gold"})])
    assert events[0].status == "rejected"
    assert "invalid_choice:gold" in events[0].reason

    events = engine.step([Action("ann", "collect", {"source": "cache", "resource": "medkit"})])
    assert events[0].status == "accepted"
    assert world.get("ann").state["medkit"] == 3

    # capacity clamps the deposit to 2
    events = engine.step([Action("ann", "deposit", {"target": "clinic", "resource": "medkit"})])
    assert events[0].status == "accepted"
    assert world.get("clinic").state["medkit"] == 2
    assert world.get("ann").state["medkit"] == 1

    # drained cache rejects with a teaching reason
    events = engine.step([Action("ann", "collect", {"source": "cache", "resource": "medkit"})])
    assert events[0].status == "rejected"
    assert events[0].reason == "source:nothing_stored_in:cache"


def test_radio_reaches_shared_channel_only():
    world = flat_world()
    for agent, place in (("ann", "west"), ("bob", "east"), ("cyn", "east")):
        world.add_entity(Entity(agent, "agent"))
        world.add_relation(Relation(agent, "at", place))
    handset = Entity("hs-1", "item", components={"radio": Radio("rescue"), "carryable": Carryable()})
    world.add_entity(handset)
    world.add_relation(Relation("ann", "holds", "hs-1"))
    world.add_entity(Entity("hs-2", "item", components={"radio": Radio("rescue")}))
    world.add_relation(Relation("bob", "holds", "hs-2"))
    # cyn has no radio

    pack = comms_pack()
    schemas = {a.name: a for a in pack.actions}
    sim = Simulation(world, schemas, ["ann", "bob", "cyn"], seed=4)
    sim.attach("ann", lambda obs: Act("radio", {"body": "report in"}) if obs["time"] == 0 else None)
    heard = []
    sim.attach("bob", lambda obs: heard.extend(obs["messages"]) or None)
    sim.attach("cyn", lambda obs: heard.append(("cyn", m)) if (m := obs["messages"]) else None)
    sim.run(until_ms=20_000)
    assert [m["body"] for m in heard if isinstance(m, dict)] == ["report in"]
    assert not [h for h in heard if isinstance(h, tuple)], "cyn has no radio, must hear nothing"


def test_blocker_closes_routes_and_repair_reopens():
    world = flat_world()
    world.add_entity(Entity("ann", "agent", tags=frozenset({"skill:mech"})))
    world.add_relation(Relation("ann", "at", "mid"))
    world.add_entity(Entity(
        "bridge", "fixture",
        components={
            "damageable": Damageable(),
            "blocks": Blocks(routes=(("mid", "east"),)),
        },
        state={"integrity": 0, "max_integrity": 2},
    ))
    world.add_relation(Relation("bridge", "at", "mid"))
    world.add_entity(Entity("box", "item", components={
        "carryable": Carryable(), "repair_tool": RepairTool(power=1, skill="mech")}))
    world.add_entity(Entity("bob", "agent"))
    world.add_relation(Relation("bob", "at", "mid"))
    world.add_relation(Relation("ann", "holds", "box"))

    engine = engine_for(world, damage_pack(), inventory_pack())
    # on_build synced blocker state: route is closed both ways
    route = world.relation("mid", "route", "east")
    assert route.state["open"] is False and route.state["blocked_by"] == "bridge"

    # bob lacks the skill via the tool requirement
    world.remove_relation("ann", "holds", "box")
    world.add_relation(Relation("bob", "holds", "box"))  # steal for a moment
    events = engine.step([Action("bob", "repair", {"item": "box", "target": "bridge"})])
    assert events[0].reason == "missing_skill:mech"
    world.remove_relation("bob", "holds", "box")
    world.add_relation(Relation("ann", "holds", "box"))

    for _ in range(2):
        events = engine.step([Action("ann", "repair", {"item": "box", "target": "bridge"})])
        assert events[0].status == "accepted"
    assert world.get("bridge").state["integrity"] == 2
    assert world.relation("mid", "route", "east").state["open"] is True

    # third repair: already at max
    events = engine.step([Action("ann", "repair", {"item": "box", "target": "bridge"})])
    assert events[0].reason == "at_max:integrity"


def test_boarding_respects_capacity_under_contention():
    world = flat_world()
    for agent in ("p1", "p2", "p3"):
        world.add_entity(Entity(agent, "agent"))
        world.add_relation(Relation(agent, "at", "mid"))
    world.add_entity(Entity("train", "vehicle",
                            components={"boardable": Boardable(capacity=2)},
                            state={"onboard": 0, "capacity": 2}))
    world.add_relation(Relation("train", "at", "mid"))
    engine = engine_for(world, vehicles_pack())

    events = engine.step([
        Action("p1", "board", {"vehicle": "train"}),
        Action("p2", "board", {"vehicle": "train"}),
        Action("p3", "board", {"vehicle": "train"}),
    ])
    statuses = sorted((e.actor, e.status) for e in events)
    assert statuses.count(("p1", "accepted")) + statuses.count(("p2", "accepted")) \
        + statuses.count(("p3", "accepted")) == 2
    assert world.get("train").state["onboard"] == 2
    rejected = [e for e in events if e.status == "rejected"]
    assert rejected[0].reason == "full"


def test_production_gather_craft_and_auto_produce():
    world = flat_world()
    world.add_entity(Entity("ann", "agent"))
    world.add_relation(Relation("ann", "at", "west"))
    world.add_entity(Entity("vein", "fixture",
                            components={"resource_node": ResourceNode("iron_ore", per_gather=2)},
                            state={"iron_ore": 3}))
    world.add_relation(Relation("vein", "at", "west"))
    world.add_entity(Entity("furnace-1", "fixture", template="furnace",
                            components={"producer": Producer(("smelt",), auto=True)},
                            state={"iron_ore": 0, "coal": 1, "iron_plate": 0}))
    world.add_relation(Relation("furnace-1", "at", "west"))

    pack = production_pack(
        craft=[CraftRecipe("gear", {"iron_plate": 1}, {"gear": 1})],
        produce=[ProduceRecipe("smelt", ("furnace",), {"iron_ore": 1}, {"iron_plate": 1},
                               fuel={"coal": 1})],
    )
    engine = engine_for(world, pack)
    assert engine.step([Action("ann", "gather", {"node": "vein"})])[0].status == "accepted"
    assert world.get("ann").state["iron_ore"] == 2
    assert engine.step([Action("ann", "gather", {"node": "vein"})])[0].status == "accepted"
    assert world.get("ann").state["iron_ore"] == 3  # clamped to remaining 1
    # node empty now: tool/requirement rejects
    events = engine.step([Action("ann", "gather", {"node": "vein"})])
    assert events[0].status == "rejected"

    # feed the furnace and let the auto process smelt
    world.get("furnace-1").state["iron_ore"] = 1
    tick = pack.processes[0].fn
    deltas = tick(world, 0, None)
    for delta in deltas:
        world.apply(delta)
    assert world.get("furnace-1").state["iron_plate"] == 1
    assert world.get("furnace-1").state["coal"] == 0

    # craft consumes the plate ann doesn't have -> teaching rejection
    events = engine.step([Action("ann", "craft", {"recipe": "gear"})])
    assert events[0].status == "rejected"


def test_encounter_full_battle_to_knockout():
    world = flat_world()
    for agent, stats, hp in (("ash", Combatant(attack=6, defense=2), 12),
                             ("gary", Combatant(attack=2, defense=1), 6)):
        world.add_entity(Entity(agent, "agent", components={"combatant": stats},
                                state={"hp": hp, "wins": 0}))
        world.add_relation(Relation(agent, "at", "mid"))
    engine = engine_for(world, encounters_pack(), seed=13)

    events = engine.step([Action("ash", "challenge", {"target": "gary"})])
    assert events[0].status == "accepted"
    battles = world.by_kind("encounter")
    assert len(battles) == 1
    battle = battles[0]
    assert world.get("ash").state["battle"] == battle.id
    assert battle.state["turn"] == "gary"  # challenged party strikes first

    # ash can't act out of turn
    events = engine.step([Action("ash", "strike", {"style": "fierce"})])
    assert events[0].reason == "waiting_on:gary"

    # alternate strikes until someone drops
    for _ in range(40):
        turn = world.get(battle.id).state["turn"] if world.maybe(battle.id) else None
        if turn is None:
            break
        engine.step([Action(turn, "strike", {"style": "fierce"})])
    assert world.maybe(battle.id) is None, "battle should have ended"
    ash, gary = world.get("ash"), world.get("gary")
    assert ash.state["battle"] == "" and gary.state["battle"] == ""
    assert ash.state["wins"] + gary.state["wins"] == 1
    loser = gary if ash.state["wins"] else ash
    assert loser.state["hp"] == 0 and loser.state["fainted"] is True
