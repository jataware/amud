"""Control-plane lifecycle hardening: lease release + TTL expiry, protocol
negotiation enforcement, malformed-payload handling at the transport, and
truthful terminal statuses for crashed runs.
"""
import asyncio

import pytest

pytest.importorskip("fastapi.testclient")
import httpx  # noqa: E402

from warren.client import WarrenClient  # noqa: E402
from warren.protocol import PROTOCOL_VERSION  # noqa: E402
from warren.serve import create_app  # noqa: E402
from warren.serve.store import InMemoryRunStore, LeaseConflict  # noqa: E402


# ------------------------------------------------------------------ leases


def test_store_lease_ttl_and_activity_refresh():
    """Injected clock: a lease lapses after the TTL, any authenticated
    activity (validate) renews it, and release frees it immediately."""
    now = {"t": 0.0}
    store = InMemoryRunStore(ttl_s=10.0, clock=lambda: now["t"])
    token = store.claim("run-1", "a")

    with pytest.raises(LeaseConflict):
        store.claim("run-1", "a")                    # live lease conflicts
    assert store.claim("run-1", "a", lease=token) == token   # idempotent

    now["t"] = 8.0
    assert store.validate("run-1", "a", token)       # activity refreshes...
    now["t"] = 17.0
    assert store.validate("run-1", "a", token)       # ...so still live at 17
    now["t"] = 28.0                                  # 17 + 10 < 28: lapsed
    assert not store.validate("run-1", "a", token)
    fresh = store.claim("run-1", "a")                # reclaimable, new token
    assert fresh != token

    store.release("run-1", "a", "wrong-token")       # unauthenticated: no-op
    assert store.lease_of("run-1", "a") == fresh
    store.release("run-1", "a", fresh)
    assert store.lease_of("run-1", "a") is None
    assert store.claim("run-1", "a") != fresh


def test_release_endpoint_frees_the_agent():
    async def main():
        app = create_app()
        transport = httpx.ASGITransport(app=app)
        async with WarrenClient("http://t", transport=transport) as client:
            run = await client.create_run("bridge_repair", seed=3,
                                          controlled_agents=["engineer-1"])
            agent = await run.claim("engineer-1")

            with pytest.raises(httpx.HTTPStatusError) as err:
                await run.claim("engineer-1")        # still leased
            assert err.value.response.status_code == 409

            async with httpx.AsyncClient(transport=transport,
                                         base_url="http://t") as http:
                path = f"/v1/runs/{run.run_id}/agents/engineer-1/release"
                denied = await http.post(path, params={"lease": "wrong"})
                assert denied.status_code == 403     # release is token-authed

            await agent.release()
            agent2 = await run.claim("engineer-1")   # fresh token succeeds
            assert agent2.lease != agent.lease
            assert (await agent2.briefing()).agent_id == "engineer-1"

    asyncio.run(main())


def test_lease_ttl_expiry_allows_reclaim_over_http():
    async def main():
        app = create_app(lease_ttl_s=0.05)
        transport = httpx.ASGITransport(app=app)
        async with WarrenClient("http://t", transport=transport) as client:
            run = await client.create_run("bridge_repair", seed=3,
                                          controlled_agents=["engineer-1"])
            agent = await run.claim("engineer-1")
            await asyncio.sleep(0.1)                 # lease lapses, client "crashed"
            agent2 = await run.claim("engineer-1")   # no token needed anymore
            assert agent2.lease != agent.lease

    asyncio.run(main())


# ------------------------------------------------- protocol negotiation


def test_protocol_mismatch_is_refused_with_409():
    async def main():
        app = create_app()
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport,
                                     base_url="http://t") as http:
            run_id = (await http.post("/v1/runs", params={"scenario": "bridge_repair",
                                                          "seed": 3},
                                      json={})).json()["run_id"]
            mismatched = await http.get(f"/v1/runs/{run_id}",
                                        headers={"X-Warren-Protocol": "warren-agent/99"})
            assert mismatched.status_code == 409
            assert mismatched.headers["X-Warren-Protocol"] == PROTOCOL_VERSION

            # absent header stays accepted; response advertises the version
            bare = await http.get(f"/v1/runs/{run_id}")
            assert bare.status_code == 200
            assert bare.headers["X-Warren-Protocol"] == PROTOCOL_VERSION

            # matching header accepted
            matching = await http.get(f"/v1/runs/{run_id}",
                                      headers={"X-Warren-Protocol": PROTOCOL_VERSION})
            assert matching.status_code == 200

    asyncio.run(main())


# ------------------------------------------- malformed command payloads


def test_type_confused_commands_reject_cleanly_over_http():
    """{"sleep_ms": "500"} must produce a teaching ``rejected`` receipt (and
    a pollable record), never a 500; non-string ids are 422 (undeduplicable
    requests are malformed at the transport)."""
    async def main():
        app = create_app()
        transport = httpx.ASGITransport(app=app)
        async with WarrenClient("http://t", transport=transport) as client:
            run = await client.create_run("bridge_repair", seed=3,
                                          controlled_agents=["engineer-1"])
            agent = await run.claim("engineer-1")
            env = await agent.next_observation(wait=5.0)

            async with httpx.AsyncClient(transport=transport,
                                         base_url="http://t") as http:
                path = f"/v1/runs/{run.run_id}/agents/engineer-1/commands"
                response = await http.post(path, params={"lease": agent.lease},
                                           json={"command_id": "c-typo",
                                                 "observation_id": env.observation_id,
                                                 "sleep_ms": "500"})
                assert response.status_code == 200
                receipt = response.json()
                assert receipt["status"] == "rejected"
                assert "integer" in receipt["detail"]
                # recorded normally: dedup and polling see the same verdict
                polled = await agent.receipt("c-typo")
                assert polled.status == "rejected"

                bad_id = await http.post(path, params={"lease": agent.lease},
                                         json={"command_id": 7,
                                               "observation_id": env.observation_id,
                                               "noop": True})
                assert bad_id.status_code == 422

    asyncio.run(main())


# --------------------------------------------------- crashed run hygiene


def test_crashed_run_reports_crashed_and_refuses_claims():
    """A sim task that dies must be observed: status becomes ``crashed`` (not
    a stale ``running``), observation polls say so, and claims on the ended
    run fail cleanly with 410."""
    async def main():
        app = create_app()
        transport = httpx.ASGITransport(app=app)
        async with WarrenClient("http://t", transport=transport) as client:
            run = await client.create_run("bridge_repair", seed=3,
                                          controlled_agents=["engineer-1"])
            agent = await run.claim("engineer-1")
            live = app.state.runs[run.run_id]

            def boom():
                raise RuntimeError("kaboom")

            live.sim._evaluate_goals = boom          # next batch close crashes
            env = await agent.next_observation(wait=5.0)
            await agent.noop(env.observation_id)     # lets the batch proceed

            with pytest.raises(RuntimeError):
                await live.task
            for _ in range(20):                      # let done-callbacks land
                if live.status == "crashed":
                    break
                await asyncio.sleep(0.01)
            assert live.status == "crashed"
            assert (await run.status()) == "crashed"

            # 410 detail is truthful now
            async with httpx.AsyncClient(transport=transport,
                                         base_url="http://t") as http:
                poll = await http.get(
                    f"/v1/runs/{run.run_id}/agents/engineer-1/observations",
                    params={"lease": agent.lease, "after": env.seq, "wait": 0.1})
                assert poll.status_code == 410
                assert poll.json()["detail"] == "run ended: crashed"

                claim = await http.post(
                    f"/v1/runs/{run.run_id}/agents/engineer-1/claim")
                assert claim.status_code == 410
                assert "crashed" in claim.json()["detail"]

    asyncio.run(main())
