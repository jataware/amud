"""Perception: sight radius, hidden state, minimap, golden observation text."""
from warren.core import (
    ActionSchema,
    Delivery,
    Duration,
    Entity,
    EntityParam,
    Relation,
    StrParam,
    Take,
    Unheld,
    World,
)
from warren.perception import Glyph, Perception, PerceptionSpec, Theme
from warren.runtime import Act, Goal, RuntimeConfig, Simulation, state_at_least
from warren.space import GridSpace, Terrain, move_to_action

GRASS = Terrain("grass")
TREE = Terrain("tree", walkable=False)


def build_sim(spec: PerceptionSpec, theme: Theme | None = None) -> Simulation:
    world = World()
    GridSpace("meadow", rows=[
        ".....",
        "..T..",
        ".....",
    ], legend={".": GRASS, "T": TREE}).compile(world)
    world.add_entity(Entity("scout", "agent", template="scout", name="Robin",
                            state={"hp": 10, "_suspicion": 3}))
    world.add_relation(Relation("scout", "at", "meadow:2,2"))
    world.add_entity(Entity("wolf", "agent", template="wolf", name="a grey wolf",
                            state={"hp": 6}))
    world.add_relation(Relation("wolf", "at", "meadow:4,2"))
    world.add_entity(Entity("map-1", "item", name="crumpled map"))
    world.add_relation(Relation("map-1", "at", "meadow:0,0"))
    world.add_entity(Entity("horn-1", "item", name="brass horn"))
    world.add_relation(Relation("scout", "holds", "horn-1"))

    schemas = {
        "take": ActionSchema(
            name="take",
            params={"item": EntityParam(kind="item", scope="colocated")},
            require=[Unheld("$item")],
            effects=[Take("$item")],
            describe="Pick up an item.",
        ),
        "move_to": move_to_action(hop_ms=500),
        "say": ActionSchema(
            name="say",
            params={"body": StrParam()},
            delivers=Delivery(to_param="", body_param="body"),
            describe="Speak to everyone here.",
        ),
    }
    sim = Simulation(
        world, schemas, ["scout", "wolf"], seed=9,
        config=RuntimeConfig(latencies={"local": Duration(100, 100)}),
        goals=[Goal("find_map", state_at_least("scout", "has_map", 1),
                    "Recover the lost map.", deadline_ms=120_000)],
        observer=Perception(spec, theme),
    )
    return sim


def test_sight_zero_sees_own_cell_only():
    sim = build_sim(PerceptionSpec(sight=0, minimap=False))
    obs = sim.observer.build(sim, "scout", "start")
    assert [v["id"] for v in obs.sight] == []          # wolf is 2 cells away
    assert [v["id"] for v in obs.inventory] == ["horn-1"]


def test_sight_radius_reveals_neighbors_with_positions():
    sim = build_sim(PerceptionSpec(sight=2, minimap=False))
    obs = sim.observer.build(sim, "scout", "start")
    ids = {v["id"]: v for v in obs.sight}
    assert "wolf" in ids                               # chebyshev distance 2
    assert ids["wolf"]["at"] == "meadow:4,2"
    assert "map-1" in ids                              # (0,0) is also distance 2

    narrow = build_sim(PerceptionSpec(sight=1, minimap=False))
    obs1 = narrow.observer.build(narrow, "scout", "start")
    assert obs1.sight == []                            # both are out of a 1-radius


def test_hidden_state_never_leaks():
    sim = build_sim(PerceptionSpec(sight=2, hide_state=("hp",)))
    obs = sim.observer.build(sim, "scout", "start")
    wolf = next(v for v in obs.sight if v["id"] == "wolf")
    assert "state" not in wolf                          # hp hidden by spec
    sim2 = build_sim(PerceptionSpec(sight=2))
    obs2 = sim2.observer.build(sim2, "scout", "start")
    wolf2 = next(v for v in obs2.sight if v["id"] == "wolf")
    assert wolf2["state"] == {"hp": 6}                  # _suspicion never shown
    text = obs2.text
    assert "_suspicion" not in text


def test_minimap_marks_self_terrain_and_others():
    theme = Theme({"template:wolf": Glyph("🐺", "w"), "terrain:tree": Glyph("🌲", "T")})
    sim = build_sim(PerceptionSpec(sight=2, minimap=True, minimap_radius=2), theme)
    obs = sim.observer.build(sim, "scout", "start")
    rows = obs.minimap.splitlines()
    assert rows[2][2] == "@"          # self at center
    assert rows[1][2] == "T"          # tree north of scout
    assert rows[2][4] == "w"          # wolf east
    assert rows[0][0] == "i"          # the dropped map renders as an item
    assert rows[0][1] == "."          # plain grass


def test_golden_observation_text():
    theme = Theme({"template:wolf": Glyph("🐺", "w"), "terrain:tree": Glyph("🌲", "T")})
    sim = build_sim(PerceptionSpec(sight=2, minimap=True, minimap_radius=1), theme)
    obs = sim.observer.build(sim, "scout", "start")
    expected = "\n".join([
        "[t=0s] You are Robin (scout) at meadow:2,2.",
        "Your state: hp 10.",
        "Goals:",
        "  - Recover the lost map. (deadline t=120s) [0/1]",
        "You carry: brass horn [horn-1].",
        "You see:",
        "  - crumpled map [map-1] @ meadow:0,0",
        "  - a grey wolf [wolf] (wolf, hp 6) @ meadow:4,2",
        "Exits: meadow:1,2, west; meadow:3,2, east.",
        "Map (@ is you):",
        "  .T.",
        "  .@.",
        "  " + "   ",   # bottom row is off-grid: three blank cells
        "Actions available:",
        "  - move_to(dest ∈ [meadow:1,2, meadow:3,2]) — Walk to a place, however far.",
        "  - say(body: string) — Speak to everyone here.",
        "Reply with one action, or wait.",
    ])
    assert obs.text == expected, f"observation text drifted:\n{obs.text}"


def test_actor_sees_own_state_but_not_hidden_fields():
    """Regression: observations exposed everyone's state except the actor's
    own — Ash couldn't see his own HP."""
    from scenarios.pokemon_lite import build_scenario

    sim = build_scenario().simulation()
    obs = sim.observer.build(sim, "ash", "probe")
    assert obs.you["state"]["hp"] == sim.world.get("ash").state["hp"]
    assert "Your state: hp" in obs.text
    assert not any(key.startswith("_") for key in obs.you.get("state", {}))

    # hide_state applies to self-views too
    spec_sim = build_scenario().simulation()
    spec_sim.observer.spec = type(spec_sim.observer.spec)(
        sight=spec_sim.observer.spec.sight, minimap=False, minimap_radius=1,
        hide_state=("hp",))
    hidden = spec_sim.observer.build(spec_sim, "ash", "probe")
    assert "hp" not in hidden.you.get("state", {})


def test_minimap_never_leaks_entities_outside_sight():
    """Regression: minimap occupant glyphs were drawn for every cell within
    minimap_radius, revealing entities the sight radius should hide."""
    from warren.author import ScenarioDef
    from warren.space import GridSpace, Terrain

    s = ScenarioDef("leaktest")
    s.space(GridSpace("g", rows=["......."], legend={".": Terrain("grass")}))
    s.agent("me", at="g:0,0")
    s.agent("secret", at="g:3,0")     # inside minimap_radius, outside sight
    s.perception(PerceptionSpec(sight=2, minimap=True, minimap_radius=3))
    sim = s.build().simulation()
    obs = sim.observer.build(sim, "me", "probe")
    assert [v["id"] for v in obs.sight] == []
    assert obs.minimap.count("a") == 0     # no live glyph beyond sight
    assert "@" in obs.minimap              # self still renders


def _watch_events(procs, *, sight=1, until_ms=15_000):
    """A watcher at g:0,0 of a 1x5 strip records every event it witnesses."""
    from warren.core import Delta, Entity, Relation, World
    from warren.runtime import Process, Simulation

    world = World()
    GridSpace("g", rows=["....."], legend={".": GRASS}).compile(world)
    world.add_entity(Entity("watcher", "agent"))
    world.add_relation(Relation("watcher", "at", "g:0,0"))
    world.add_entity(Entity("statue", "fixture", name="statue"))
    world.add_relation(Relation("statue", "at", "g:0,0"))
    sim = Simulation(world, {}, ["watcher"], seed=0, processes=procs,
                     observer=Perception(PerceptionSpec(sight=sight)))
    seen: list[dict] = []
    sim.attach("watcher", lambda obs: seen.extend(obs.events) or None)
    sim.run(until_ms=until_ms)
    return sim, seen


def test_despawn_of_visible_entity_is_witnessed():
    """Regression: event visibility was computed against the current world,
    where a despawned entity's id can never be visible — a fixture vanishing
    from the observer's own cell went entirely unseen (spawns were seen)."""
    from warren.core import Delta
    from warren.runtime import Process

    def vanish(w, t, rng):
        return Delta(despawn=("statue",)) if w.maybe("statue") else None

    sim, seen = _watch_events([Process("vanish", every_ms=1_000, fn=vanish)])
    assert sim.world.maybe("statue") is None
    assert any(e["action"] == "vanish" for e in seen), \
        "despawn of an entity in the observer's own cell must be witnessed"


def test_train_departure_is_witnessed_by_bystander():
    """Regression: a civilian beside a departing train (train + riders
    despawn in one delta) never saw it leave."""
    from warren.core import Delta, Entity, Relation, World
    from warren.runtime import Process, Simulation

    world = World()
    GridSpace("g", rows=["..."], legend={".": GRASS}).compile(world)
    world.add_entity(Entity("bystander", "agent"))
    world.add_relation(Relation("bystander", "at", "g:0,0"))
    world.add_entity(Entity("train-1", "vehicle", template="train"))
    world.add_relation(Relation("train-1", "at", "g:0,0"))
    world.add_entity(Entity("rider-1", "agent"))
    world.add_relation(Relation("rider-1", "at", "train-1"))

    def depart(w, t, rng):
        if w.maybe("train-1") and t >= 2_000:
            return Delta(despawn=("rider-1", "train-1"))
        return None

    sim = Simulation(world, {}, ["bystander"], seed=0,
                     processes=[Process("depart", every_ms=1_000, fn=depart)],
                     observer=Perception(PerceptionSpec(sight=1)))
    seen: list[dict] = []
    sim.attach("bystander", lambda obs: seen.extend(obs.events) or None)
    sim.run(until_ms=10_000)
    assert sim.world.maybe("train-1") is None
    assert any(e["action"] == "depart" for e in seen), \
        "a bystander must witness the train it was standing beside departing"


def test_route_change_at_own_cell_is_witnessed_but_not_far_away():
    """Regression: events touching only PLACE entities were invisible even at
    the agent's own cell (visible_ids never included places), and
    Delta.touched_entities dropped the dst of set_relation_state."""
    from warren.core import Delta
    from warren.runtime import Process

    def close_near(w, t, rng):
        r = w.relation("g:0,0", "route", "g:1,0")
        if r and r.state.get("open", True):
            return Delta(set_relation_state=(
                ("g:0,0", "route", "g:1,0", "open", False),))
        return None

    _, seen = _watch_events([Process("close_near", every_ms=1_000, fn=close_near)])
    assert any(e["action"] == "close_near" for e in seen), \
        "a route closing at the observer's own cell must be witnessed"

    def close_far(w, t, rng):
        r = w.relation("g:3,0", "route", "g:4,0")
        if r and r.state.get("open", True):
            return Delta(set_relation_state=(
                ("g:3,0", "route", "g:4,0", "open", False),))
        return None

    _, seen_far = _watch_events([Process("close_far", every_ms=1_000, fn=close_far)])
    assert not any(e["action"] == "close_far" for e in seen_far), \
        "a route closing outside sight must stay unseen"


def test_sight_truncation_keeps_colocated_entities():
    """Regression: cells_in_radius returned a lexicographic sort, so the
    sight budget could drop the item at the agent's own feet while keeping a
    distant crowd."""
    from warren.core import Entity, Relation, World
    from warren.runtime import Simulation

    world = World()
    GridSpace("m", rows=["." * 12] * 12, legend={".": GRASS}).compile(world)
    world.add_entity(Entity("me", "agent"))
    world.add_relation(Relation("me", "at", "m:9,9"))
    world.add_entity(Entity("gem", "item", name="the gem"))
    world.add_relation(Relation("gem", "at", "m:9,9"))
    n = 0
    for cell in ["m:10,10", "m:10,11", "m:10,7", "m:10,8", "m:10,9",
                 "m:11,10", "m:11,11"]:                 # sort before "m:9,9"
        for _ in range(7):
            world.add_entity(Entity(f"crowd-{n}", "agent"))
            world.add_relation(Relation(f"crowd-{n}", "at", cell))
            n += 1
    sim = Simulation(world, {}, ["me"], seed=0,
                     observer=Perception(PerceptionSpec(sight=2, max_sight=40)))
    obs = sim.observer.build(sim, "me", "probe")
    ids = [v["id"] for v in obs.sight]
    assert "gem" in ids, "the colocated item must survive sight truncation"
    assert ids[0] == "gem"                              # own cell enumerated first
    assert obs.omitted == {"sight": 10}                 # 50 entities, budget 40


def test_event_truncation_is_surfaced():
    """Regression: the events section silently clipped to max_recent_events
    with no omitted count, unlike sight/messages/inventory."""
    from warren.core import Delta
    from warren.runtime import Process, RuntimeConfig, Simulation
    from warren.core import Entity, Relation, World

    world = World()
    GridSpace("g", rows=["."], legend={".": GRASS}).compile(world)
    world.add_entity(Entity("watcher", "agent"))
    world.add_relation(Relation("watcher", "at", "g:0,0"))
    world.add_entity(Entity("statue", "fixture", name="statue"))
    world.add_relation(Relation("statue", "at", "g:0,0"))

    def tick(w, t, rng):
        return Delta(inc_state=(("statue", "chips", 1),))

    sim = Simulation(world, {}, ["watcher"], seed=0,
                     processes=[Process("tick", every_ms=100, fn=tick)],
                     config=RuntimeConfig(max_recent_events=5),
                     observer=Perception(PerceptionSpec(sight=1)))
    sim.run(until_ms=3_000)
    obs = sim.observer.build(sim, "watcher", "probe")
    assert len(obs.events) == 5
    assert obs.omitted.get("events", 0) > 0
    assert f"({obs.omitted['events']} older events omitted)" in obs.text


def test_observation_size_is_budgeted():
    """Regression: a crowded cell or message burst produced unbounded prompts
    (1000 items + 1000 messages ~ 165k chars). Overflow becomes counts."""
    from warren.author import ScenarioDef
    from warren.space import GridSpace, Terrain

    s = ScenarioDef("budget")
    s.space(GridSpace("g", rows=["..."], legend={".": Terrain("grass")}))
    s.agent("me", at="g:0,0")
    for i in range(500):
        s.item(f"junk-{i:03d}", at="g:0,0")
    s.perception(PerceptionSpec(sight=1))
    sim = s.build().simulation()
    for i in range(500):
        sim._inbox["me"].append({"from": "x", "body": "y" * 80,
                                 "sent_at": i, "received_at": i})
    obs = sim.observer.build(sim, "me", "probe")
    assert len(obs.sight) == 40
    assert len(obs.messages) == 12
    assert obs.messages[-1]["received_at"] == 499     # newest kept
    assert obs.omitted == {"sight": 460, "messages": 488}
    assert len(obs.text) < 6_000
    assert "+460 more here" in obs.text
    assert "488 older messages dropped" in obs.text
