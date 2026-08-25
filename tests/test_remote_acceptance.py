"""Acceptance: remote NPCs and server NPCs sharing one run, over real HTTP
plumbing (httpx ASGI transport against the FastAPI app), including client
crash/reclaim, envelope redelivery, duplicate commands, and the trace audit
chain. No AI involved — the remote 'clients' run the same scripted policies
as the server crew, just on the far side of the wire.
"""
import asyncio
from types import SimpleNamespace

import pytest

pytest.importorskip("fastapi.testclient")
import httpx  # noqa: E402

from warren.client import RunEndedError, WarrenClient  # noqa: E402
from warren.protocol import Command  # noqa: E402
from warren.serve import create_app  # noqa: E402


class WireObs(SimpleNamespace):
    """Attribute view over an envelope's structured observation, so the
    scenario's policy functions run unchanged on the client side."""


async def drive_policy(agent, policy, *, wait=3.0, on_envelope=None):
    """Client-side loop: answer every observation with the policy's decision."""
    from warren.runtime import Act
    from warren.runtime.simulation import Sleep

    memory = {}
    while True:
        try:
            envelope = await agent.next_observation(wait=wait)
        except RunEndedError:
            return
        if envelope is None:
            continue
        if on_envelope is not None:
            await on_envelope(envelope)
        decision = policy(WireObs(**envelope.observation), memory)
        if isinstance(decision, Act):
            await agent.act(envelope.observation_id, decision.name, decision.args)
        elif isinstance(decision, Sleep):
            await agent.sleep(envelope.observation_id, decision.ms)
        else:
            await agent.noop(envelope.observation_id)


def bridge_policies():
    from scenarios.bridge_repair import solution_runners

    runners = solution_runners()
    return {agent: runner.fn for agent, runner in runners.items()
            if hasattr(runner, "fn")}


def test_remote_and_server_npcs_share_a_run():
    async def main():
        app = create_app()
        transport = httpx.ASGITransport(app=app)
        policies = bridge_policies()
        async with WarrenClient("http://warren.test", transport=transport) as client:
            run = await client.create_run(
                "bridge_repair", seed=3,
                controlled_agents=["engineer-1", "medic-1"],   # remote NPCs
                npc_policy="solution")                          # coord-1 stays server-side
            assert run.manifest.protocol == "warren-agent/0"
            assert run.manifest.params["controlled_agents"] == ["engineer-1", "medic-1"]

            engineer = await run.claim("engineer-1")
            medic = await run.claim("medic-1")
            saved_lease = engineer.lease

            briefing = await engineer.briefing()
            assert briefing.role == "engineer"
            assert briefing.content_hash.startswith("sha256:")
            assert any(t["name"] == "repair" for t in briefing.tool_catalog)
            # audience scoping: the engineer's public objective only
            assert [o["id"] for o in briefing.objectives] == ["deliver_medkits"]

            first_seqs = {}

            # --- engineer: crash after the first envelope, then reclaim ----
            env0 = await engineer.next_observation(wait=5.0)
            assert env0 is not None and env0.sim_time_ms == 0
            first_seqs["engineer-1"] = env0.seq
            # client dies here; a fresh process re-claims with the saved lease
            engineer2 = await run.claim("engineer-1", lease=saved_lease)
            assert engineer2.lease == saved_lease
            redelivered = await engineer2.next_observation(wait=5.0)
            assert redelivered.observation_id == env0.observation_id  # at-least-once

            # --- duplicate command: retried submission is accepted once ----
            fixed_id = "c-retry-1"
            receipt1 = await engineer2.act(redelivered.observation_id, "take",
                                           {"item": "toolbox-1"}, command_id=fixed_id)
            receipt2 = await engineer2.act(redelivered.observation_id, "take",
                                           {"item": "toolbox-1"}, command_id=fixed_id)
            assert receipt1.status == "accepted"
            assert receipt2.status == "duplicate"

            # --- both remote agents got their first envelopes in one batch --
            medic_env = await medic.next_observation(wait=5.0)
            assert medic_env.sim_time_ms == 0
            assert medic_env.seq == first_seqs["engineer-1"] == 0

            # --- run both policies to completion --------------------------
            await asyncio.gather(
                drive_policy(engineer2, policies["engineer-1"]),
                drive_policy(medic, policies["medic-1"]),
            )
            assert await run.status() == "completed"

            # exactly one accepted `take` despite the duplicate submission
            async with httpx.AsyncClient(transport=transport,
                                         base_url="http://warren.test") as http:
                records = (await http.get(f"/runs/{run.run_id}/trace")).json()["records"]
            takes = [r for r in records if r.get("kind") == "event"
                     and r.get("action") == "take" and r.get("status") == "accepted"
                     and r.get("actor") == "engineer-1"]
            assert len(takes) == 1

    asyncio.run(main())


def test_trace_carries_the_audit_chain():
    async def main():
        app = create_app()
        transport = httpx.ASGITransport(app=app)
        policies = bridge_policies()
        async with WarrenClient("http://warren.test", transport=transport) as client:
            run = await client.create_run("bridge_repair", seed=3,
                                          controlled_agents=["engineer-1"],
                                          npc_policy="solution")
            engineer = await run.claim("engineer-1")
            briefing = await engineer.briefing()
            seen_ids = []

            async def note(envelope):
                seen_ids.append(envelope.observation_id)
                assert envelope.briefing_revision == briefing.revision

            await drive_policy(engineer, policies["engineer-1"], on_envelope=note)
            assert await run.status() == "completed"

            # the spectator history (same records as the JSONL trace) must
            # carry observation + command ids on every answered remote wake
            async with httpx.AsyncClient(transport=transport,
                                         base_url="http://warren.test") as http:
                records = (await http.get(f"/runs/{run.run_id}/trace")).json()["records"]
            header = records[0]
            assert header["engine_version"]              # manifest lineage
            remote_wakes = [r for r in records if r.get("kind") == "wake"
                            and r.get("agent") == "engineer-1" and r.get("remote")]
            assert remote_wakes, "no audited remote wakes in the trace"
            audited_obs = {r["remote"]["observation_id"] for r in remote_wakes}
            assert audited_obs <= set(seen_ids)          # ids match what the client saw
            assert all(r["remote"]["command_id"] for r in remote_wakes)
            assert seen_ids, "remote agent answered at least one observation"

    asyncio.run(main())


def test_scaled_run_with_remote_conductors():
    """Both pathways at scale: two remote conductors drive the evacuation's
    trains over the wire while 38 server-side agents run locally."""
    async def main():
        from scenarios.train_evacuation import build_scenario, solution_runners

        app = create_app()
        transport = httpx.ASGITransport(app=app)
        # find two conductor ids for this seed without touching the server's sim
        scenario = build_scenario(seed=7)
        conductors = [a for a in scenario.agent_ids
                      if scenario.world.get(a).has_tag("skill:conduct")][:2]
        runners = solution_runners(scenario)
        policies = {a: runners[a].fn for a in conductors}

        async with WarrenClient("http://warren.test", transport=transport) as client:
            run = await client.create_run("train_evacuation", seed=7,
                                          controlled_agents=conductors,
                                          npc_policy="solution")
            handles = [await run.claim(c) for c in conductors]
            await asyncio.gather(*(
                drive_policy(handle, policies[handle.agent_id])
                for handle in handles))
            assert await run.status() == "completed"

    asyncio.run(main())
