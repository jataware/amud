"""Pacing and the serve layer (serve tests skip without fastapi)."""
import asyncio
import time

import pytest

from scenarios.bridge_repair import build_scenario, solution_runners


def test_pace_couples_sim_time_to_wall_clock():
    scenario = build_scenario()
    sim = scenario.simulation(seed=3, runners=solution_runners())

    async def timed():
        start = time.monotonic()
        # 23s of sim at 100x should take ~0.23s of wall time
        await sim.arun(pace=100.0)
        return time.monotonic() - start

    wall = asyncio.run(timed())
    assert sim.mission_status() == "completed"
    expected = sim.time / 1000 / 100
    assert wall >= expected * 0.8
    assert wall < expected + 2.0


def test_unpaced_run_is_fast():
    scenario = build_scenario()
    sim = scenario.simulation(seed=3, runners=solution_runners())
    start = time.monotonic()
    sim.run()
    assert time.monotonic() - start < 5.0


def _serve_deps_available() -> bool:
    """The serve test needs fastapi AND starlette's TestClient transport —
    check everything it imports, not just the headline package."""
    try:
        from fastapi.testclient import TestClient  # noqa: F401
        return True
    except Exception:
        return False


@pytest.mark.skipif(
    not _serve_deps_available(),
    reason="fastapi not installed",
)
def test_serve_streams_history_and_live_tail():
    from fastapi.testclient import TestClient
    from warren.serve import create_app

    app = create_app()
    with TestClient(app) as client:
        created = client.post("/runs?scenario=bridge_repair&seed=3&pace=200").json()
        run_id = created["run_id"]

        with client.websocket_connect(f"/runs/{run_id}/ws") as ws:
            first = ws.receive_json()
            assert first["kind"] == "header"
            assert first["scenario"] == "bridge_repair"
            second = ws.receive_json()
            assert second["kind"] == "genesis"
            kinds = set()
            for _ in range(120):
                record = ws.receive_json()
                kinds.add(record["kind"])
                if record["kind"] == "end":
                    break
            assert "event" in kinds and "wake" in kinds

        runs = client.get("/runs").json()
        assert runs[0]["scenario"] == "bridge_repair"

        page = client.get(f"/runs/{run_id}/viewer")
        assert page.status_code == 200
        assert "WARREN_WS" in page.text
