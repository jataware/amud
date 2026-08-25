"""WarrenClient: control agents in a hosted simulation over warren-agent/0.

Depends only on the protocol models and httpx — never on the engine. Usage:

    async with WarrenClient("http://127.0.0.1:8000") as client:
        run = await client.create_run("bridge_repair",
                                      controlled_agents=["engineer-1"])
        agent = await run.claim("engineer-1")
        briefing = await agent.briefing()
        async for envelope in agent.observations():
            receipt = await agent.act(envelope.observation_id,
                                      "move_to", {"dest": "bridge_deck"})
"""
from __future__ import annotations

import uuid
from typing import Any, AsyncIterator
from urllib.parse import quote

import httpx


def _q(segment: str) -> str:
    """URL-quote one path segment. Ids may contain characters httpx would
    otherwise re-interpret (`#` starts a fragment, `/` a new segment,
    `?` a query); quoting keeps the id opaque on the wire."""
    return quote(str(segment), safe="")

from ..protocol import (
    PROTOCOL_VERSION,
    AgentBriefing,
    Command,
    CommandReceipt,
    ObservationEnvelope,
    ScenarioManifest,
)

__all__ = ["WarrenClient", "RunHandle", "AgentHandle", "RunEndedError"]


class RunEndedError(Exception):
    """The run reached a terminal state; ``status`` carries it."""

    def __init__(self, status: str):
        super().__init__(status)
        self.status = status


class WarrenClient:
    def __init__(self, base_url: str, *, transport: Any = None):
        self._http = httpx.AsyncClient(
            base_url=base_url, transport=transport,
            headers={"X-Warren-Protocol": PROTOCOL_VERSION}, timeout=40.0)

    async def __aenter__(self) -> "WarrenClient":
        return self

    async def __aexit__(self, *exc) -> None:
        await self.close()

    async def close(self) -> None:
        await self._http.aclose()

    async def create_run(self, scenario: str, *, seed: int = 0,
                         pace: float | None = None,
                         controlled_agents: list[str] | None = None,
                         npc_policy: str = "solution") -> "RunHandle":
        params: dict[str, Any] = {"scenario": scenario, "seed": seed}
        if pace is not None:
            params["pace"] = pace
        response = await self._http.post("/v1/runs", params=params, json={
            "controlled_agents": controlled_agents or [],
            "npc_policy": npc_policy,
        })
        response.raise_for_status()
        payload = response.json()
        return RunHandle(self._http, payload["run_id"],
                         ScenarioManifest.from_dict(payload["manifest"]))

    async def run(self, run_id: str) -> "RunHandle":
        response = await self._http.get(f"/v1/runs/{_q(run_id)}")
        response.raise_for_status()
        payload = response.json()
        manifest = (ScenarioManifest.from_dict(payload["manifest"])
                    if payload.get("manifest") else None)
        return RunHandle(self._http, run_id, manifest)


class RunHandle:
    def __init__(self, http: httpx.AsyncClient, run_id: str,
                 manifest: ScenarioManifest | None):
        self._http = http
        self.run_id = run_id
        self.manifest = manifest

    async def status(self) -> str:
        response = await self._http.get(f"/v1/runs/{_q(self.run_id)}")
        response.raise_for_status()
        return response.json()["status"]

    async def claim(self, agent_id: str, *, lease: str | None = None) -> "AgentHandle":
        """Claim (or, with a saved ``lease`` token, re-claim after a crash)."""
        params: dict[str, Any] = {"protocol": PROTOCOL_VERSION}
        if lease is not None:
            params["lease"] = lease
        response = await self._http.post(
            f"/v1/runs/{_q(self.run_id)}/agents/{_q(agent_id)}/claim", params=params)
        response.raise_for_status()
        payload = response.json()
        return AgentHandle(self._http, self.run_id, agent_id, payload["lease"])


class AgentHandle:
    def __init__(self, http: httpx.AsyncClient, run_id: str, agent_id: str, lease: str):
        self._http = http
        self.run_id = run_id
        self.agent_id = agent_id
        self.lease = lease
        self.cursor = -1

    def _path(self, tail: str) -> str:
        return f"/v1/runs/{_q(self.run_id)}/agents/{_q(self.agent_id)}/{tail}"

    async def briefing(self) -> AgentBriefing:
        response = await self._http.get(self._path("briefing"),
                                        params={"lease": self.lease})
        response.raise_for_status()
        return AgentBriefing.from_dict(response.json())

    async def next_observation(self, *, wait: float = 25.0) -> ObservationEnvelope | None:
        """One long-poll. None on timeout; RunEndedError on a terminal run."""
        response = await self._http.get(self._path("observations"), params={
            "lease": self.lease, "after": self.cursor, "wait": wait})
        if response.status_code == 204:
            return None
        if response.status_code == 410:
            raise RunEndedError(response.json().get("detail", "ended"))
        response.raise_for_status()
        envelope = ObservationEnvelope.from_dict(response.json())
        self.cursor = envelope.seq
        return envelope

    async def observations(self, *, wait: float = 25.0) -> AsyncIterator[ObservationEnvelope]:
        """Iterate observations until the run ends."""
        while True:
            try:
                envelope = await self.next_observation(wait=wait)
            except RunEndedError:
                return
            if envelope is not None:
                yield envelope

    async def submit(self, command: Command) -> CommandReceipt:
        response = await self._http.post(self._path("commands"),
                                         params={"lease": self.lease},
                                         json=command.to_dict())
        response.raise_for_status()
        return CommandReceipt.from_dict(response.json())

    async def act(self, observation_id: str, action: str, args: dict | None = None,
                  *, command_id: str | None = None) -> CommandReceipt:
        return await self.submit(Command(
            command_id=command_id or f"c-{uuid.uuid4().hex[:12]}",
            observation_id=observation_id, action=action, args=dict(args or {})))

    async def sleep(self, observation_id: str, ms: int, *,
                    command_id: str | None = None) -> CommandReceipt:
        return await self.submit(Command(
            command_id=command_id or f"c-{uuid.uuid4().hex[:12]}",
            observation_id=observation_id, sleep_ms=ms))

    async def noop(self, observation_id: str, *,
                   command_id: str | None = None) -> CommandReceipt:
        return await self.submit(Command(
            command_id=command_id or f"c-{uuid.uuid4().hex[:12]}",
            observation_id=observation_id, noop=True))

    async def receipt(self, command_id: str) -> CommandReceipt:
        response = await self._http.get(self._path(f"commands/{_q(command_id)}"),
                                        params={"lease": self.lease})
        response.raise_for_status()
        return CommandReceipt.from_dict(response.json())

    async def release(self) -> None:
        """Free this agent's lease so another client can claim it."""
        response = await self._http.post(self._path("release"),
                                         params={"lease": self.lease})
        response.raise_for_status()
