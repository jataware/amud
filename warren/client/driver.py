"""The framework-agnostic integration point for AI-driven agents.

A *policy* is one async function::

    async def policy(briefing: AgentBriefing,
                     envelope: ObservationEnvelope) -> ClientDecision

Anything that can implement that signature — pydantic-ai, LangChain, a raw
SDK loop, a human at a REPL — plugs into ``drive_agent`` and gets the whole
protocol handled for it: long-polling, deterministic command ids (idempotent
retries), rejected-payload fallback, and run termination.
"""
from __future__ import annotations

import asyncio
import sys
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

import httpx

from ..protocol import AgentBriefing, Command, ObservationEnvelope
from . import AgentHandle, RunEndedError, RunHandle


@dataclass(frozen=True)
class ClientDecision:
    """What a policy wants to do about one observation. Mirrors the engine's
    decision space: exactly one of action / sleep_ms / noop."""

    action: str | None = None
    args: dict[str, Any] = field(default_factory=dict)
    sleep_ms: int | None = None
    reason: str = ""     # free-form; useful for logs and agent memory

    def to_command(self, observation_id: str, command_id: str) -> Command:
        if self.action:
            return Command(command_id=command_id, observation_id=observation_id,
                           action=self.action, args=dict(self.args))
        if self.sleep_ms is not None:
            return Command(command_id=command_id, observation_id=observation_id,
                           sleep_ms=self.sleep_ms)
        return Command(command_id=command_id, observation_id=observation_id, noop=True)


AgentPolicy = Callable[[AgentBriefing, ObservationEnvelope], Awaitable[ClientDecision]]


def _is_transient(exc: Exception) -> bool:
    """Network faults and server-side (5xx) errors are worth retrying; 4xx
    are contract errors and must surface immediately."""
    if isinstance(exc, httpx.TransportError):
        return True
    return (isinstance(exc, httpx.HTTPStatusError)
            and exc.response.status_code >= 500)


async def _with_retries(fn: Callable[[], Awaitable[Any]], *,
                        attempts: int, backoff_s: float) -> Any:
    """Call ``fn`` retrying transient transport faults with short exponential
    backoff. Idempotency is the caller's job (deterministic command ids)."""
    delay = backoff_s
    for attempt in range(1, attempts + 1):
        try:
            return await fn()
        except (httpx.TransportError, httpx.HTTPStatusError) as exc:
            if not _is_transient(exc) or attempt == attempts:
                raise
            await asyncio.sleep(delay)
            delay *= 2


async def drive_agent(handle: AgentHandle, policy: AgentPolicy, *,
                      wait: float = 25.0,
                      on_decision: Callable[[ObservationEnvelope, ClientDecision], None] | None = None,
                      transport_attempts: int = 4,
                      backoff_s: float = 0.25,
                      ) -> None:
    """Answer every observation with the policy's decision until the run ends.

    Command ids derive from the observation id, so a networking retry of the
    same decision is idempotent (an accepted original is replayed as a
    ``duplicate``; a rejected one is re-judged). A policy exception or a
    protocol-rejected payload degrades to a noop for that observation — one
    bad decision never wedges the agent. Transient transport faults (network
    errors, 5xx) are retried ``transport_attempts`` times with exponential
    backoff starting at ``backoff_s``.
    """
    briefing = await _with_retries(handle.briefing,
                                   attempts=transport_attempts, backoff_s=backoff_s)
    while True:
        try:
            envelope = await _with_retries(
                lambda: handle.next_observation(wait=wait),
                attempts=transport_attempts, backoff_s=backoff_s)
        except RunEndedError:
            return
        if envelope is None:
            continue
        try:
            decision = await policy(briefing, envelope)
        except Exception:
            decision = ClientDecision(reason="policy error; waiting")
        command = decision.to_command(envelope.observation_id,
                                      f"cmd-{envelope.observation_id}")
        receipt = await _with_retries(lambda: handle.submit(command),
                                      attempts=transport_attempts,
                                      backoff_s=backoff_s)
        if receipt.status == "rejected":
            fallback = Command(command_id=f"cmd-{envelope.observation_id}/fallback",
                               observation_id=envelope.observation_id, noop=True)
            receipt = await _with_retries(lambda: handle.submit(fallback),
                                          attempts=transport_attempts,
                                          backoff_s=backoff_s)
        if on_decision is not None:
            on_decision(envelope, decision)


async def drive_agents(run: RunHandle, policies: dict[str, AgentPolicy], *,
                       wait: float = 25.0) -> str:
    """Claim and drive several agents concurrently; returns the terminal
    run status. One agent's terminal failure does not abandon its siblings:
    every driver is awaited to completion, and failures are re-raised
    together at the end."""
    handles = [await run.claim(agent_id) for agent_id in policies]
    results = await asyncio.gather(*(
        drive_agent(handle, policies[handle.agent_id], wait=wait)
        for handle in handles), return_exceptions=True)
    errors = [r for r in results if isinstance(r, BaseException)]
    if errors:
        if len(errors) == 1:
            raise errors[0]
        if sys.version_info >= (3, 11):
            raise ExceptionGroup("agent drivers failed", errors)  # noqa: F821
        raise errors[0]
    return await run.status()
