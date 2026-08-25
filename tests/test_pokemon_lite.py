"""Pokemon-lite acceptance: Ash reaches the gym and beats Brock."""
from scenarios.pokemon_lite import build_scenario, solution_runners


def test_ash_earns_the_badge():
    scenario = build_scenario()
    sim = scenario.simulation(seed=11, runners=solution_runners())
    status = sim.run(until_ms=600_000)
    world = sim.world
    assert status == "completed", (
        f"mission {status}; ash at {world.place_of('ash')} "
        f"hp={world.maybe('ash').state if world.maybe('ash') else '?'}\n"
        + "\n".join(f"{e.time} {e.actor} {e.action} {e.status} {e.reason}"
                    for e in sim.engine.events[-30:])
    )
    assert world.get("brock").state["fainted"] is True
    assert world.get("ash").state["wins"] >= 1
    # battles actually happened as multi-turn encounters
    strikes = [e for e in sim.engine.events if e.action == "strike" and e.status == "accepted"]
    assert len(strikes) >= 3


def test_wilds_ambush_travellers_crossing_tall_grass():
    scenario = build_scenario()
    sim = scenario.simulation(seed=2, runners=solution_runners())
    sim.run(until_ms=600_000)
    challenges = [e for e in sim.engine.events
                  if e.action == "challenge" and e.status == "accepted"]
    wild_fights = [e for e in challenges if e.actor.startswith("wild-")]
    # not guaranteed every seed, but seed=2 routes ash through occupied grass
    assert challenges, "someone should have fought"
    # movement was interrupted rather than continued mid-battle
    aborted = [e for e in sim.engine.events if e.status == "aborted"]
    if wild_fights:
        assert any("in_battle" in e.reason for e in aborted)


def test_no_agent_is_briefed_to_defeat_itself():
    """Regression: the badge goal had no audience, so Brock's observation
    read 'Defeat Brock at Pewter Gym.'"""
    scenario = build_scenario()
    sim = scenario.simulation()
    for who, expect in (("brock", {"defend_gym"}), ("ash", {"badge"}), ("misty", {"badge"})):
        obs = sim.observer.build(sim, who, "probe")
        assert {g["id"] for g in obs.goals} == expect, (who, obs.goals)
    wild = sim.observer.build(sim, "wild-1", "probe")
    assert {g["id"] for g in wild.goals} == set()
