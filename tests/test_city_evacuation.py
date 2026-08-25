"""City evacuation acceptance: 100 agents, rumors, group work, deadline."""
import pytest

from scenarios.city_evacuation import RUBBLE_WEIGHT, build_scenario, solution_runners
from warren.agents import ScriptedRunner
from warren.core import Delta, Relation
from warren.runtime import Act


@pytest.fixture(scope="module")
def full_run():
    scenario = build_scenario(seed=7)
    sim = scenario.simulation(seed=7, runners=solution_runners(scenario))
    status = sim.run(until_ms=600_000)
    return scenario, sim, status


def test_hundred_agents_evacuate(full_run):
    scenario, sim, status = full_run
    assert len(scenario.agent_ids) == 100
    assert status == "completed", (
        f"mission {status}; goals: {[g.view() for g in sim.goals]}")
    board = sim.world.get("scoreboard").state
    assert board["evacuated"] == board["total"] == 82
    # staff never evacuate: all marshals and conductors survive the run
    staff = [a for a in scenario.agent_ids
             if sim.world.maybe(a) and sim.world.get(a).has_tag("staff")]
    assert len(staff) == 18


def test_information_actually_flows(full_run):
    """The scenario is an information problem: dispatch radio, platform
    announcements, and mid-walk phone relays must all be load-bearing."""
    _, sim, _ = full_run
    counts = {"radio": 0, "say": 0, "call": 0}
    for event in sim.engine.events:
        if event.action in counts and event.status == "accepted":
            counts[event.action] += 1
    assert counts["radio"] >= 20, counts   # marshals on the dispatch net
    assert counts["say"] >= 50, counts     # platform announcements
    assert counts["call"] >= 20, counts    # civilians relaying while walking


def _park_civilians_at_rubble(scenario, agents):
    world = scenario.world
    for agent in agents:
        here = world.place_of(agent)
        world.apply(Delta(del_rel=((agent, "at", here),),
                          add_rel=(Relation(agent, "at", "metro:4,10"),)))


def test_rubble_needs_a_full_crew():
    """Two heavers are not enough; the third (within the window) clears the
    bridge and reopens its routes."""
    scenario = build_scenario(seed=1, n_civilians=3, n_conductors=0)
    civs = [a for a in scenario.agent_ids
            if scenario.world.get(a).template == "civilian"]
    _park_civilians_at_rubble(scenario, civs)

    two = {civs[0]: ScriptedRunner([Act("heave", {"rubble": "rubble-1"})]),
           civs[1]: ScriptedRunner([Act("heave", {"rubble": "rubble-1"})])}
    sim = scenario.simulation(seed=1, runners=two)
    sim.run(until_ms=12_000)
    rubble = sim.world.maybe("rubble-1")
    assert rubble is not None
    assert rubble.state["heavers_now"] == 2
    assert sim.world.relation("metro:4,10", "route", "metro:4,11").state["open"] is False

    scenario = build_scenario(seed=1, n_civilians=3, n_conductors=0)
    civs = [a for a in scenario.agent_ids
            if scenario.world.get(a).template == "civilian"]
    _park_civilians_at_rubble(scenario, civs)
    three = {c: ScriptedRunner([Act("heave", {"rubble": "rubble-1"})]) for c in civs}
    assert len(three) == RUBBLE_WEIGHT
    sim = scenario.simulation(seed=1, runners=three)
    sim.run(until_ms=12_000)
    assert sim.world.maybe("rubble-1") is None
    for src, dst in (("metro:4,10", "metro:4,11"), ("metro:4,11", "metro:4,12")):
        assert sim.world.relation(src, "route", dst).state["open"] is True
        assert sim.world.relation(dst, "route", src).state["open"] is True


def test_depart_classifies_crew_by_skill_and_evacuates_belongings():
    """Regression: depart classified riders by template=='civilian', so a
    marshal aboard was teleported to the depot as if crew (and later
    re-injected by rail_service); and despawned riders' held phones survived
    as permanently unplaced orphans."""
    scenario = build_scenario(seed=3)
    world = scenario.world
    train_id = "train-1"
    civ = next(a for a in scenario.agent_ids
               if world.get(a).template == "civilian" and world.held_by(a))
    phone = world.held_by(civ)[0].id
    conductor = "conductor-1"
    marshal = "marshal-1"

    runners = {conductor: ScriptedRunner([Act("depart", {"train": train_id})])}
    sim = scenario.simulation(seed=3, runners=runners)
    for rider in (civ, marshal, conductor):
        here = sim.world.place_of(rider)
        sim.world.apply(Delta(del_rel=((rider, "at", here),),
                              add_rel=(Relation(rider, "at", train_id),)))
    sim.run(until_ms=12_000)

    assert sim.world.maybe(train_id) is None
    # the conductor (skill:conduct) is crew: rides out and waits at the depot
    assert sim.world.place_of(conductor) == "depot"
    # the marshal is just a passenger: evacuated like anyone else, not crew
    assert sim.world.maybe(marshal) is None
    assert sim.world.get("scoreboard").state["evacuated"] == 2
    # the rider's phone left with them — no unplaced orphan entity
    assert sim.world.maybe(civ) is None
    assert sim.world.maybe(phone) is None


def test_determinism_same_seed_same_history():
    def history(seed):
        scenario = build_scenario(seed=seed, n_civilians=20, n_conductors=4)
        sim = scenario.simulation(seed=seed, runners=solution_runners(scenario))
        sim.run(until_ms=120_000)
        return [(e.seq, e.time, e.actor, e.action, e.status) for e in sim.engine.events]

    assert history(9) == history(9)
