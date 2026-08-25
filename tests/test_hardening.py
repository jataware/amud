"""Adversarial/hardening tests: chaos agents, replay equivalence, edge cases."""
import importlib
import json

import pytest

from warren.agents import RandomRunner
from warren.core import Delta, Entity, Relation, World
from warren.core.events import deserialize_delta
from warren.core.world import deserialize_world, serialize_world
from warren.runtime import Act, Process, Simulation
from warren.space import GridSpace, Terrain, move_to_action
from warren.viz import TraceRecorder

SCENARIOS = [
    "bridge_repair",
    "train_evacuation",
    "pokemon_lite",
    "factorio_lite",
    "overcooked_lite",
    "saboteur_bridge",
]


@pytest.mark.parametrize("name", SCENARIOS)
def test_chaos_agents_never_crash_the_engine(name):
    """Every agent acts randomly from its offered suggestions for two sim
    minutes. Whatever happens must adjudicate cleanly — impossible states are
    the kernel's job to prevent, not the runners'."""
    module = importlib.import_module(f"scenarios.{name}")
    scenario = module.build_scenario(seed=1)
    runners = {
        agent_id: RandomRunner(seed=index)
        for index, agent_id in enumerate(scenario.agent_ids + scenario.npc_ids)
    }
    sim = scenario.simulation(seed=1, runners=runners)
    sim.run(until_ms=120_000)

    world = sim.world   # the run mutates the sim's clone; scenario.world stays genesis
    # invariants that must hold regardless of what the monkeys did
    for entity in world.by_kind("vehicle"):
        if entity.has("boardable"):
            skill = entity.component("boardable").crew_skill
            aboard = [e for e in world.occupants(entity.id) if e.kind == "agent"]
            crew = [e for e in aboard if skill and e.has_tag(f"skill:{skill}")]
            passengers = [e for e in aboard if e not in crew]
            # cab crew occupy without taking a seat, so onboard counts passengers
            assert entity.state["onboard"] == len(passengers) <= entity.state["capacity"]
    for item_id in list(world.entities):
        holders = world.relations_to(item_id, "holds")
        assert len(holders) <= 1, f"{item_id} has {len(holders)} holders"
    # battles must never dangle: every battle references two live combatants,
    # and every agent's battle pointer resolves to a battle with a live opponent
    for battle in world.by_kind("encounter"):
        for side in ("a", "b"):
            combatant = world.maybe(str(battle.state.get(side, "")))
            assert combatant is not None, \
                f"{battle.id} references despawned combatant ({side})"
    for agent_id in scenario.agent_ids + scenario.npc_ids:
        entity = world.maybe(agent_id)
        if entity is not None and entity.kind == "agent":
            battle_id = entity.state.get("battle")
            if battle_id:
                battle = world.maybe(str(battle_id))
                assert battle is not None, "dangling battle reference"
                opponent = (battle.state["b"] if battle.state["a"] == agent_id
                            else battle.state["a"])
                assert world.maybe(str(opponent)) is not None, \
                    f"{agent_id} is stuck in a battle with despawned {opponent}"


@pytest.mark.parametrize("name", ["bridge_repair", "train_evacuation", "pokemon_lite"])
def test_trace_replay_reproduces_final_world(name):
    """genesis + fold(event deltas) must equal the live final world — the
    contract the viewer, scoring, and replay all depend on."""
    module = importlib.import_module(f"scenarios.{name}")
    scenario = module.build_scenario(seed=5)
    import inspect
    fn = module.solution_runners
    wants = any(p.name == "scenario" for p in inspect.signature(fn).parameters.values())
    runners = fn(scenario) if wants else fn()
    sim = scenario.simulation(seed=5, runners=runners)
    recorder = TraceRecorder(sim, {"desc": scenario.desc})
    sim.run(until_ms=400_000)
    recorder.finish()

    genesis = next(r for r in recorder.records if r["kind"] == "genesis")
    replayed = deserialize_world(genesis["world"])
    for record in recorder.records:
        if record["kind"] == "event":
            replayed.apply(deserialize_delta(record["delta"]))

    assert serialize_world(replayed) == serialize_world(sim.world)


def test_same_process_reruns_are_identical():
    """Two sims built and run back-to-back in one process must produce
    byte-identical histories (regression: battle ids came from a module-global
    counter and drifted on the second run)."""
    from scenarios.pokemon_lite import build_scenario, solution_runners

    def run():
        scenario = build_scenario()
        sim = scenario.simulation(seed=11, runners=solution_runners())
        sim.run(until_ms=300_000)
        return [(e.seq, e.time, e.actor, e.action, e.status, e.reason,
                 json.dumps(e.args, sort_keys=True)) for e in sim.engine.events]

    assert run() == run()


def _walking_world():
    world = World()
    GridSpace("road", rows=["....."], legend={".": Terrain("dirt")}).compile(world)
    world.add_entity(Entity("ann", "agent"))
    world.add_relation(Relation("ann", "at", "road:0,0"))
    world.get("road:4,0").tags = frozenset({"poi"})
    return world


def test_despawn_mid_walk_stops_the_plan_cleanly():
    world = _walking_world()

    def vanish(w, time, rng):
        if time == 1_500 and w.maybe("ann"):
            return Delta(despawn=("ann",))
        return None

    sim = Simulation(world, {"move_to": move_to_action(hop_ms=1_000)}, ["ann"], seed=0,
                     processes=[Process("vanish", every_ms=1_500, fn=vanish)])
    sim.attach("ann", lambda obs: Act("move_to", {"dest": "road:4,0"})
               if obs["place"] == "road:0,0" else None)
    sim.run(until_ms=20_000)
    assert world.maybe("ann") is None
    # no progress events after the despawn
    late = [e for e in sim.engine.events
            if e.actor == "ann" and e.status == "progress" and e.time > 1_500]
    assert late == []


def test_message_to_agent_who_despawned_in_flight():
    from warren.core import ActionSchema, Delivery, Duration, StrParam
    from warren.runtime import RuntimeConfig

    world = World()
    GridSpace("room", rows=["."], legend={".": Terrain("floor")}).compile(world)
    for agent in ("ann", "bob"):
        world.add_entity(Entity(agent, "agent"))
        world.add_relation(Relation(agent, "at", "room:0,0"))

    say = ActionSchema(name="say", params={"body": StrParam()},
                       delivers=Delivery(to_param="", body_param="body"))

    def vanish(w, time, rng):
        if w.maybe("bob"):
            return Delta(despawn=("bob",))
        return None

    sim = Simulation(
        world, {"say": say}, ["ann", "bob"], seed=0,
        config=RuntimeConfig(latencies={"local": Duration(500, 500)}),
        processes=[Process("vanish", every_ms=200, fn=vanish)],
    )
    sim.attach("ann", lambda obs: Act("say", {"body": "hello?"}) if obs["time"] == 0 else None)
    sim.run(until_ms=5_000)   # delivery at t=500 targets a dead agent: no crash
    assert sim.telemetry["messages_sent"] == 1
    assert sim.telemetry["messages_delivered"] == 0


def test_aborted_walk_frees_the_body_lane_immediately():
    """Regression: _finish_plan used a tautological condition; after an abort
    the agent must be able to act again right away, not at planned arrival."""
    world = _walking_world()

    def close_road(w, time, rng):
        if time == 1_500:
            return Delta(set_relation_state=(
                ("road:1,0", "route", "road:2,0", "open", False),))
        return None

    decisions = []

    def runner(obs):
        if obs["time"] == 0:
            return Act("move_to", {"dest": "road:4,0"})
        if obs["reason"] == "action_completed" and not decisions:
            decisions.append(obs["time"])
            return Act("move_to", {"dest": "road:0,0"})  # turn back immediately
        return None

    sim = Simulation(world, {"move_to": move_to_action(hop_ms=1_000)}, ["ann"], seed=0,
                     processes=[Process("close", every_ms=1_500, fn=close_road)])
    sim.attach("ann", runner)
    sim.run(until_ms=30_000)
    aborted = [e for e in sim.engine.events if e.status == "aborted"]
    assert aborted, "walk should have aborted at the closed road"
    busy_rejections = [e for e in sim.engine.events if "busy:" in e.reason]
    assert busy_rejections == [], "lane should be free immediately after abort"
    assert world.place_of("ann") == "road:0,0"


def test_opponent_despawn_mid_battle_frees_the_survivor():
    """Regression: a combatant despawning mid-battle left the battle dangling
    with turn pointing at the ghost — the survivor's strike/flee were rejected
    forever (waiting_on:<ghost>) and not_in_battle gated movement, bricking
    the agent for the rest of the run."""
    from warren.mechanics import Combatant, encounters_pack
    from warren.mechanics.encounters import not_in_battle

    world = World()
    GridSpace("g", rows=["..."], legend={".": Terrain("d")}).compile(world)
    for agent_id in ("alice", "bob"):
        world.add_entity(Entity(agent_id, "agent",
                                components={"combatant": Combatant(2, 1)},
                                state={"hp": 50, "max_hp": 50}))
        world.add_relation(Relation(agent_id, "at", "g:0,0"))
    pack = encounters_pack()
    schemas = {a.name: a for a in pack.actions}
    schemas["move_to"] = move_to_action(hop_ms=500, hop_guard=not_in_battle)
    world.get("g:2,0").tags = frozenset({"poi"})

    def vanish_bob(w, time, rng):
        if time >= 5_000 and w.maybe("bob"):
            return Delta(despawn=("bob",))
        return None

    sim = Simulation(world, schemas, ["alice", "bob"], seed=0,
                     processes=[Process("vanish", every_ms=1_000, fn=vanish_bob),
                                *pack.processes])

    def alice(obs):
        if obs["you"]["state"].get("battle"):
            return Act("flee", {})
        if any(t["action"] == "challenge" for t in obs["tools"]):
            return Act("challenge", {"target": "bob"})
        if obs["place"] != "g:2,0":
            return Act("move_to", {"dest": "g:2,0"})
        return None

    sim.attach("alice", alice)
    sim.attach("bob", lambda obs: None)   # bob never takes his turn, then dies
    sim.run(until_ms=40_000)

    survivor = sim.world.get("alice")
    assert not survivor.state.get("battle"), "survivor still shackled to a ghost"
    assert not [e for e in sim.world.by_kind("encounter")], "battle must despawn"
    assert sim.world.place_of("alice") == "g:2,0", "survivor must be free to move"


def test_battle_reaper_cleans_up_even_if_survivor_never_acts():
    """A dangling battle must not outlive its ghost combatant even when the
    survivor takes no battle action at all (chaos runners guarantee nothing)."""
    from warren.mechanics import Combatant, encounters_pack

    world = World()
    GridSpace("g", rows=["."], legend={".": Terrain("d")}).compile(world)
    for agent_id in ("ann", "ben"):
        world.add_entity(Entity(agent_id, "agent",
                                components={"combatant": Combatant()},
                                state={"hp": 5}))
        world.add_relation(Relation(agent_id, "at", "g:0,0"))
    pack = encounters_pack()
    schemas = {a.name: a for a in pack.actions}

    def vanish_ben(w, time, rng):
        if time >= 2_000 and w.maybe("ben"):
            return Delta(despawn=("ben",))
        return None

    sim = Simulation(world, schemas, ["ann", "ben"], seed=0,
                     processes=[Process("vanish", every_ms=1_000, fn=vanish_ben),
                                *pack.processes])
    sim.attach("ann", lambda obs: Act("challenge", {"target": "ben"})
               if obs["time"] == 0 else None)   # then never acts again
    sim.attach("ben", lambda obs: None)
    sim.run(until_ms=30_000)
    assert not [e for e in sim.world.by_kind("encounter")]
    assert not sim.world.get("ann").state.get("battle")


def test_boardable_capacity_without_state_mirror_is_not_full():
    """Regression: _HasBerth read only state['capacity'] (default 0), so a
    scenario attaching Boardable(capacity=n) without mirroring it into state
    got a permanently full vehicle."""
    from warren.mechanics import Boardable, vehicles_pack

    world = World()
    GridSpace("g", rows=["."], legend={".": Terrain("d")}).compile(world)
    world.add_entity(Entity("cart", "vehicle",
                            components={"boardable": Boardable(capacity=2)}))
    world.add_relation(Relation("cart", "at", "g:0,0"))
    for agent_id in ("ann", "ben", "cam"):
        world.add_entity(Entity(agent_id, "agent"))
        world.add_relation(Relation(agent_id, "at", "g:0,0"))
    pack = vehicles_pack()
    schemas = {a.name: a for a in pack.actions}
    sim = Simulation(world, schemas, ["ann", "ben", "cam"], seed=0)
    for agent_id in ("ann", "ben", "cam"):
        sim.attach(agent_id, lambda obs: Act("board", {"vehicle": "cart"})
                   if obs["time"] == 0 else None)
    sim.run(until_ms=5_000)
    aboard = [e.id for e in sim.world.occupants("cart")]
    assert len(aboard) == 2, f"component capacity must admit boarders: {aboard}"
    full = [e for e in sim.engine.events if e.reason == "full"]
    assert len(full) == 1     # the third boarder honestly bounced


def test_trace_final_goals_record_matches_end_status():
    """Regression: goals evaluate after the last event flushes, so the
    terminal goal state must be emitted by finish()."""
    from scenarios.bridge_repair import build_scenario, solution_runners
    from warren.viz import record_run

    scenario = build_scenario()
    sim, recorder = record_run(scenario, seed=3, runners=solution_runners(),
                               until_ms=300_000)
    end = recorder.records[-1]
    assert end["kind"] == "end" and end["status"] == "completed"
    last_goals = [r for r in recorder.records if r["kind"] == "goals"][-1]
    assert all(g["status"] == "completed" for g in last_goals["goals"])
