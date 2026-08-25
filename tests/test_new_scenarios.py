"""Overcooked-lite and saboteur bridge acceptance."""
from scenarios.overcooked_lite import build_scenario as build_kitchen
from scenarios.overcooked_lite import solution_runners as kitchen_runners
from scenarios.saboteur_bridge import build_scenario as build_saboteur
from scenarios.saboteur_bridge import solution_runners as saboteur_runners


def test_kitchen_serves_the_rush():
    scenario = build_kitchen()
    sim = scenario.simulation(seed=2, runners=kitchen_runners())
    status = sim.run(until_ms=420_000)
    assert status == "completed", (
        f"{status}; orders={scenario.world.get('orders').state}\n"
        + "\n".join(f"{e.time} {e.actor} {e.action} {e.status} {e.reason}"
                    for e in sim.engine.events[-25:]))
    # the stations did the cooking on the clock, not the cooks
    auto = [e for e in sim.engine.events if e.actor == "process:auto_produce"]
    assert auto, "producers should have run automatically"


def test_guarded_bridge_gets_fixed_despite_saboteur():
    scenario = build_saboteur()
    sim = scenario.simulation(seed=6, runners=saboteur_runners())
    status = sim.run(until_ms=300_000)
    assert status == "completed", (
        f"{status}; bridge={scenario.world.get('bridge-1').state}\n"
        + "\n".join(f"{e.time} {e.actor} {e.action} {e.status} {e.reason}"
                    for e in sim.engine.events[-25:]))


def test_hidden_role_never_leaks_to_loyal_workers():
    scenario = build_saboteur()
    sim = scenario.simulation(seed=6, runners=saboteur_runners())
    leaked, saboteur_saw_brief = [], []

    def check_wake(record):
        text = getattr(record.observation, "text", "")
        if record.agent == "worker-3":
            if "saboteur" in text.lower():
                saboteur_saw_brief.append(record.time)
            return
        if "_role" in text or "saboteur" in text.lower() or "undermine" in text.lower():
            leaked.append((record.agent, record.time))

    sim.on_wake(check_wake)
    sim.run(until_ms=120_000)
    assert leaked == [], "loyal workers must never see the saboteur goal"
    assert saboteur_saw_brief, "the saboteur must be told their secret objective"


def test_goal_audiences_and_scoring():
    scenario = build_saboteur()
    sim = scenario.simulation(seed=6, runners=saboteur_runners())
    status = sim.run(until_ms=300_000)
    # the unscored saboteur goal never blocks the loyal mission
    assert status == "completed"
    assert sim.mission_score() == 1.0
    obs_loyal = sim.observer.build(sim, "worker-1", "start")
    obs_sab = sim.observer.build(sim, "worker-3", "start")
    assert [g["id"] for g in obs_loyal.goals] == ["hold_the_bridge"]
    assert [g["id"] for g in obs_sab.goals] == ["undermine"]


def test_unwatched_bridge_lets_sabotage_happen_unseen():
    scenario = build_saboteur()
    sim = scenario.simulation(seed=9, runners=saboteur_runners(lazy_guard=True))
    sim.run(until_ms=180_000)
    sabotages = [e for e in sim.engine.events
                 if e.action == "sabotage" and e.status == "accepted"]
    assert sabotages, "with nobody watching, the saboteur should strike"
