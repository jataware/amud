"""Bridge repair acceptance: the known-good crew completes the mission."""
from scenarios.bridge_repair import build_scenario, solution_runners
from warren.viz import TraceRecorder


def test_solution_completes_mission():
    scenario = build_scenario()
    sim = scenario.simulation(seed=3, runners=solution_runners())
    recorder = TraceRecorder(sim, {"desc": scenario.desc})
    status = sim.run(until_ms=300_000)
    recorder.finish()

    assert status == "completed", (
        f"mission {status}; goals: {[g.view() for g in sim.goals]}\n"
        + "\n".join(f"{e.time} {e.actor} {e.action} {e.status} {e.reason}"
                    for e in sim.engine.events[-30:])
    )
    world = sim.world
    assert world.get("bridge-1").state["integrity"] == 2
    assert world.relation("bridge_deck", "route", "north_bank").state["open"] is True
    assert world.get("clinic-ward").state["medkit"] == 2

    # the trace tells the same story
    kinds = {r["kind"] for r in recorder.records}
    assert {"header", "genesis", "event", "wake", "goals", "end"} <= kinds
    assert recorder.records[-1]["status"] == "completed"
    assert recorder.records[-1]["score"] == 1.0


def test_medic_cannot_cross_before_repair():
    scenario = build_scenario()
    from warren.agents import PolicyRunner
    from warren.runtime import Act

    def eager_medic(obs, mem):
        if obs.place.get("id") == "shelter":
            return Act("move_to", {"dest": "north_clinic"})
        return None

    sim = scenario.simulation(seed=1, runners={"medic-1": PolicyRunner(eager_medic)})
    sim.run(until_ms=30_000)
    rejected = [e for e in sim.engine.events
                if e.actor == "medic-1" and e.status == "rejected"]
    assert rejected and "unreachable:north_clinic" in rejected[0].reason


def test_determinism_same_seed_same_history():
    def history(seed):
        scenario = build_scenario()
        sim = scenario.simulation(seed=seed, runners=solution_runners())
        sim.run(until_ms=300_000)
        return [(e.seq, e.time, e.actor, e.action, e.status) for e in sim.engine.events]

    assert history(5) == history(5)
