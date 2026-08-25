"""A mid-action agent must be told it is busy, not offered actions it can
only get rejected for.

Regression for the bridge_repair bug where the medic — mid multi-hop walk —
was woken by a radio message, shown ``move_to`` as available, re-issued it,
and ate a ``rejected:busy``.
"""
from scenarios.bridge_repair import build_scenario, solution_runners
from warren.agents import PolicyRunner
from warren.runtime import Act


def test_busy_wake_hides_body_actions_and_says_so():
    """Freeze the sim mid-walk and inspect the observation directly."""
    scenario = build_scenario()

    seen = {}

    def nosy_medic(obs, mem):
        if obs.busy:
            seen["obs"] = obs
            return None
        if obs.place.get("id") == "shelter" and not mem.get("going"):
            mem["going"] = True
            return Act("move_to", {"dest": "south_bank"})
        return None

    sim = scenario.simulation(
        seed=3,
        runners={"medic-1": PolicyRunner(nosy_medic),
                 **{k: v for k, v in solution_runners().items() if k != "medic-1"}},
    )
    sim.run(until_ms=60_000)

    obs = seen.get("obs")
    assert obs is not None, "medic was never woken mid-walk"
    busy = obs.busy[0]
    assert busy["lane"] == "body"
    assert busy["action"] == "move_to"
    assert busy["args"]["dest"] == "south_bank"
    assert busy["until_ms"] > 0
    # the action list must not offer another body action
    assert all(t["action"] not in ("move_to", "take", "repair", "collect", "deposit")
               for t in obs.tools), [t["action"] for t in obs.tools]
    # and the text must say so, so LLM agents see it too
    assert "You are busy: move_to" in obs.text


def test_solution_crews_never_draw_busy_rejections():
    scenario = build_scenario()
    sim = scenario.simulation(seed=3, runners=solution_runners())
    status = sim.run(until_ms=300_000)
    assert status == "completed"
    busy_rejections = [e for e in sim.engine.events
                       if e.status == "rejected" and e.reason.startswith("busy:")]
    assert busy_rejections == [], [
        (e.time, e.actor, e.action, e.reason) for e in busy_rejections
    ]
