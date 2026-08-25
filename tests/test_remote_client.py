"""Client-side hardening: URL-safe ids, reconnect-after-lost-rejection,
transport-fault retries in the driver, and sibling isolation in
``drive_agents``. Server interactions run against the real FastAPI app over
httpx's ASGI transport, or against a scripted MockTransport where the test
needs to inject faults.
"""
import asyncio
import json

import pytest

pytest.importorskip("fastapi.testclient")
import httpx  # noqa: E402

from warren.client import WarrenClient  # noqa: E402
from warren.client.driver import ClientDecision, drive_agent, drive_agents  # noqa: E402
from warren.protocol import PROTOCOL_VERSION, Command  # noqa: E402
from warren.serve import create_app  # noqa: E402


def test_command_ids_with_hash_are_url_safe():
    """drive_agent-style ids contain ``#``; the client must quote path
    segments so receipt polling reaches the server untruncated."""
    async def main():
        app = create_app()
        transport = httpx.ASGITransport(app=app)
        async with WarrenClient("http://t", transport=transport) as client:
            run = await client.create_run("bridge_repair", seed=3,
                                          controlled_agents=["engineer-1"])
            agent = await run.claim("engineer-1")
            env = await agent.next_observation(wait=5.0)
            command_id = f"cmd-{env.observation_id}"      # e.g. cmd-engineer-1#0
            assert "#" in command_id
            submitted = await agent.noop(env.observation_id, command_id=command_id)
            assert submitted.status == "accepted"
            polled = await agent.receipt(command_id)
            assert polled.command_id == command_id
            assert polled.status == "accepted"

    asyncio.run(main())


def test_reconnect_after_lost_rejected_response_recovers():
    """The wedge: a submit is judged ``rejected`` but the response is lost;
    after reconnect the client retries under the same derived command_id.
    The server re-judges (rejected verdicts don't occupy their id), so a
    corrected payload is accepted and the observation is consumed."""
    async def main():
        app = create_app()
        transport = httpx.ASGITransport(app=app)
        async with WarrenClient("http://t", transport=transport) as client:
            run = await client.create_run("bridge_repair", seed=3,
                                          controlled_agents=["engineer-1"])
            agent = await run.claim("engineer-1")
            env = await agent.next_observation(wait=5.0)
            command_id = f"cmd-{env.observation_id}"

            first = await agent.submit(Command(command_id=command_id,
                                               observation_id=env.observation_id,
                                               action="fly"))
            assert first.status == "rejected"             # response "lost" here

            # fresh client process, same lease, same derived command_id
            agent2 = await run.claim("engineer-1", lease=agent.lease)
            redelivered = await agent2.next_observation(wait=5.0)
            assert redelivered.observation_id == env.observation_id
            retry = await agent2.noop(redelivered.observation_id,
                                      command_id=command_id)
            assert retry.status == "accepted"             # not duplicate-of-rejected

    asyncio.run(main())


# --------------------------------------------------------------------------
# scripted fault-injection server for the driver retry tests


def _briefing_json(agent_id: str) -> dict:
    return {"briefing_id": f"run-1/{agent_id}", "revision": 1,
            "content_hash": "sha256:test", "agent_id": agent_id,
            "role": "r", "name": agent_id, "scenario": "s", "premise": "p",
            "objectives": [], "tool_catalog": [], "conventions": {}, "notes": ""}


def _envelope_json(agent_id: str, seq: int = 0) -> dict:
    return {"run_id": "run-1", "agent_id": agent_id,
            "observation_id": f"{agent_id}#{seq}", "seq": seq,
            "sim_time_ms": 0, "reason": "start", "deadline_unix": None,
            "briefing_revision": 1, "observation": {}, "text": "hello",
            "affordances": []}


class FaultyServer:
    """MockTransport handler: per-path scripted responses, with counters so
    a test can assert what the driver actually sent."""

    def __init__(self, scripts: dict[str, list]):
        self.scripts = {path: list(steps) for path, steps in scripts.items()}
        self.calls: list[tuple[str, str, dict | None]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        body = json.loads(request.content) if request.content else None
        self.calls.append((request.method, path, body))
        if request.method == "POST" and path.endswith("/claim"):
            agent = path.rsplit("/", 2)[-2]
            return httpx.Response(200, json={"lease": f"l-{agent}",
                                             "briefing_revision": 1})
        if path == "/v1/runs/run-1":
            return httpx.Response(200, json={"run_id": "run-1", "status": "completed",
                                             "manifest": None,
                                             "controlled_agents": []})
        steps = self.scripts.get(path)
        assert steps, f"unscripted request: {request.method} {path}"
        step = steps.pop(0) if len(steps) > 1 else steps[0]
        status, payload = step
        return httpx.Response(status, json=payload)


def test_drive_agent_retries_transient_faults_with_same_command_id():
    """One 500 on the poll and one 500 on the submit must be retried (with
    the same command_id, keeping idempotency), then the run's 410 ends the
    driver cleanly."""
    base = "/v1/runs/run-1/agents/a"
    server = FaultyServer({
        f"{base}/briefing": [(500, {"detail": "hiccup"}),
                             (200, _briefing_json("a"))],
        f"{base}/observations": [(500, {"detail": "hiccup"}),
                                 (200, _envelope_json("a")),
                                 (410, {"detail": "run ended: completed"})],
        f"{base}/commands": [(500, {"detail": "hiccup"}),
                             (200, {"command_id": "cmd-a#0",
                                    "observation_id": "a#0",
                                    "status": "accepted", "detail": "",
                                    "outcome": "pending", "outcome_reason": ""})],
    })

    async def main():
        transport = httpx.MockTransport(server)
        async with WarrenClient("http://t", transport=transport) as client:
            run = await client.run("run-1")
            handle = await run.claim("a")

            async def policy(briefing, envelope):
                return ClientDecision(reason="wait")

            await drive_agent(handle, policy, wait=0.1, backoff_s=0.01)

    asyncio.run(main())
    submits = [c for c in server.calls if c[0] == "POST" and c[1].endswith("/commands")]
    assert len(submits) == 2                      # original + retry of the 500
    assert submits[0][2]["command_id"] == submits[1][2]["command_id"] == "cmd-a#0"


def test_drive_agents_does_not_abandon_siblings_on_terminal_failure():
    """A terminal (4xx) failure in one agent's driver must not abandon the
    others unawaited: the healthy sibling finishes its run, and the failure
    is re-raised at the end."""
    good, bad = "/v1/runs/run-1/agents/good", "/v1/runs/run-1/agents/bad"
    server = FaultyServer({
        f"{good}/briefing": [(200, _briefing_json("good"))],
        f"{good}/observations": [(200, _envelope_json("good")),
                                 (410, {"detail": "run ended: completed"})],
        f"{good}/commands": [(200, {"command_id": "cmd-good#0",
                                    "observation_id": "good#0",
                                    "status": "accepted", "detail": "",
                                    "outcome": "pending", "outcome_reason": ""})],
        f"{bad}/briefing": [(403, {"detail": "invalid or missing lease"})],
    })

    async def main():
        transport = httpx.MockTransport(server)
        async with WarrenClient("http://t", transport=transport) as client:
            run = await client.run("run-1")

            async def policy(briefing, envelope):
                return ClientDecision(reason="wait")

            with pytest.raises(httpx.HTTPStatusError):
                await drive_agents(run, {"bad": policy, "good": policy}, wait=0.1)

    asyncio.run(main())
    good_submits = [c for c in server.calls
                    if c[0] == "POST" and c[1] == f"{good}/commands"]
    assert good_submits, "healthy sibling was abandoned before finishing"


def test_client_sends_protocol_header():
    """Sanity: the client advertises the protocol it speaks (the server
    enforces mismatches with 409)."""
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["header"] = request.headers.get("X-Warren-Protocol")
        return httpx.Response(200, json={"run_id": "run-1", "status": "running",
                                         "manifest": None, "controlled_agents": []})

    async def main():
        async with WarrenClient("http://t",
                                transport=httpx.MockTransport(handler)) as client:
            await client.run("run-1")

    asyncio.run(main())
    assert seen["header"] == PROTOCOL_VERSION
