"""The generic run summarizer: scenario-agnostic, driven only by trace shape."""
from scenarios.bridge_repair import build_scenario, solution_runners
from warren.analysis import summarize
from warren.viz import TraceRecorder


def test_summary_extracts_the_run_generically():
    scenario = build_scenario()
    sim = scenario.simulation(seed=3, runners=solution_runners())
    recorder = TraceRecorder(sim, {"desc": scenario.desc})
    sim.run(until_ms=300_000)
    recorder.finish()

    summary = summarize(recorder.records)
    assert summary.run["scenario"] == "bridge_repair"
    assert summary.run["status"] == "completed"
    assert summary.run["score"] == 1.0
    assert summary.run["events"] > 0 and summary.run["wakes"] > 0

    by_id = {g["id"]: g for g in summary.goals}
    assert by_id["deliver_medkits"]["status"] == "completed"
    assert by_id["deliver_medkits"]["completed_at"] is not None
    # durative actions get mean durations; instants don't
    assert summary.actions["move_to"]["mean_duration_ms"] > 0
    assert summary.actions["radio"]["mean_duration_ms"] is None
    assert summary.comms["messages_delivered"] >= 2
    assert summary.agents["engineer-1"]["wakes"] > 0
    # renders without blowing up, and mentions the headline facts
    md = summary.to_markdown()
    assert "bridge_repair — completed" in md
    assert "| move_to |" in md
