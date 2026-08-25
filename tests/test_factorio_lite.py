"""Factorio-lite acceptance: two engineers bootstrap a circuit factory."""
from scenarios.factorio_lite import build_scenario, solution_runners


def test_factory_produces_circuits():
    scenario = build_scenario()
    sim = scenario.simulation(seed=4, runners=solution_runners())
    status = sim.run(until_ms=900_000)
    world = sim.world
    assert status == "completed", (
        f"mission {status}; furnace={world.maybe('furnace-1') and world.get('furnace-1').state} "
        f"assembler={world.maybe('assembler-1') and world.get('assembler-1').state}\n"
        + "\n".join(f"{e.time} {e.actor} {e.action} {e.status} {e.reason}"
                    for e in sim.engine.events[-30:])
    )
    assert world.get("assembler-1").state["circuit"] >= 2
    # producers ran on the sim clock, not via agent button-mashing
    produce_actions = [e for e in sim.engine.events
                       if e.action == "produce" and e.status == "accepted"]
    auto_events = [e for e in sim.engine.events
                   if e.actor == "process:auto_produce" and not e.delta.is_empty()]
    assert produce_actions == []
    assert len(auto_events) >= 8  # smelts + circuits happened automatically


def test_build_names_fixtures_sequentially():
    scenario = build_scenario()
    sim = scenario.simulation(seed=4, runners=solution_runners())
    sim.run(until_ms=900_000)
    assert sim.world.maybe("furnace-1") is not None
    assert sim.world.maybe("assembler-1") is not None
