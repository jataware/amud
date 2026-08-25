"""The in-memory heart of the remote protocol: one mailbox per claimed agent.

Semantics (pinned by tests/test_remote_mailbox.py):

- one outstanding observation per agent; publishing a new one supersedes
  the old (late answers get ``stale``)
- command acceptance is exactly-once per observation; per ``command_id``
  deduplication replays an *accepted* original receipt with status
  ``duplicate``. Non-accepted verdicts (rejected/stale/expired) are
  deterministic and side-effect-free, so they do not occupy their
  ``command_id`` — a retry is re-judged against current state (a client
  whose rejected response was lost in transit is never wedged behind a
  ``duplicate`` replay)
- expiry (the engine's decision timeout cancelling the runner) turns the
  outstanding observation into ``expired``; late answers say so, and the
  receipt detail carries why (decision deadline vs. run ended). Closure
  status is judged before payload validation: a malformed command answering
  a closed observation reports the closure, per the protocol taxonomy
- redelivery is at-least-once: ``next_envelope(after)`` returns the current
  outstanding envelope again after a reconnect
"""
from __future__ import annotations

import asyncio
import time as _time
from typing import Any, Callable

from ..protocol.models import (
    ACCEPTED,
    Command,
    CommandReceipt,
    DUPLICATE,
    EXPIRED,
    ObservationEnvelope,
    OUTCOME_PENDING,
    REJECTED,
    STALE,
)


class RunEnded(Exception):
    """Raised to observation waiters when the run reaches a terminal state."""


# human-readable receipt details per expiry reason (finding: close()'s
# "run_ended" must survive into late receipts, not collapse into "deadline")
_EXPIRY_DETAILS = {
    "deadline": "observation deadline passed",
    "run_ended": "run ended before a decision",
}


class AgentMailbox:
    def __init__(self, run_id: str, agent_id: str, *,
                 action_names: set[str] | None = None):
        self.run_id = run_id
        self.agent_id = agent_id
        self.action_names = action_names
        self.outstanding: ObservationEnvelope | None = None
        self.ended = False
        self._seq = 0
        self._decision: asyncio.Future | None = None
        self._changed: asyncio.Event = asyncio.Event()
        self._receipts: dict[str, CommandReceipt] = {}
        self._closed_observations: dict[str, str] = {}   # obs_id -> "answered"|"expired"|"superseded"
        self._expiry_details: dict[str, str] = {}        # obs_id -> receipt detail for expiries
        self._accepted_command: dict[str, str] = {}      # obs_id -> command_id
        self.last_answer: tuple[str, str] | None = None  # (obs_id, command_id) awaiting outcome

    # ------------------------------------------------------------ engine side
    def publish(self, envelope: ObservationEnvelope) -> None:
        if self.outstanding is not None:
            self._closed_observations.setdefault(self.outstanding.observation_id, "superseded")
        self.outstanding = envelope
        self._decision = asyncio.get_event_loop().create_future()
        self._changed.set()

    def next_seq(self) -> int:
        seq = self._seq
        self._seq += 1
        return seq

    async def wait_decision(self) -> Command:
        assert self._decision is not None
        return await self._decision

    def expire_outstanding(self, reason: str = "deadline") -> None:
        if self.outstanding is not None:
            obs_id = self.outstanding.observation_id
            self._closed_observations[obs_id] = "expired"
            self._expiry_details[obs_id] = _EXPIRY_DETAILS.get(reason, reason)
            self.outstanding = None
        if self._decision is not None and not self._decision.done():
            self._decision.cancel()
        self._decision = None

    def close(self) -> None:
        self.ended = True
        self.expire_outstanding("run_ended")
        self._changed.set()

    def record_outcome(self, outcome: str, reason: str = "") -> None:
        """Called after adjudication to fill the accepted command's receipt."""
        if self.last_answer is None:
            return
        _obs_id, command_id = self.last_answer
        receipt = self._receipts.get(command_id)
        if receipt is not None and receipt.outcome == OUTCOME_PENDING:
            receipt.outcome = outcome
            receipt.outcome_reason = reason
        self.last_answer = None

    # ------------------------------------------------------------ client side
    async def next_envelope(self, after: int = -1, *,
                            wait_s: float = 0.0) -> ObservationEnvelope | None:
        """Long-poll: the outstanding envelope with seq > ``after``, or None
        on timeout. At-least-once: an unanswered envelope is redelivered to
        every poll (reconnects included)."""
        deadline = _time.monotonic() + wait_s
        while True:
            if self.outstanding is not None and self.outstanding.seq > after:
                return self.outstanding
            if self.ended:
                raise RunEnded(self.run_id)
            remaining = deadline - _time.monotonic()
            if remaining <= 0:
                return None
            self._changed.clear()
            try:
                await asyncio.wait_for(self._changed.wait(), remaining)
            except asyncio.TimeoutError:
                return None

    def submit(self, command: Command) -> CommandReceipt:
        """Settle acceptance exactly once, deterministically.

        Exactly-once applies to *acceptance*: only an accepted original
        occupies its ``command_id`` (retries replay it as ``duplicate``).
        Non-accepted verdicts are deterministic and side-effect-free, so a
        retry of the same ``command_id`` is re-judged against current state —
        a client whose ``rejected`` response was lost can correct the payload
        and retry under the same id instead of wedging on a duplicate replay.
        """
        original = self._receipts.get(command.command_id)
        if original is not None and original.status == ACCEPTED:
            return CommandReceipt(
                command_id=original.command_id,
                observation_id=original.observation_id,
                status=DUPLICATE,
                detail=f"original status: {original.status}",
                outcome=original.outcome,
                outcome_reason=original.outcome_reason,
            )

        receipt = self._judge(command)
        self._receipts[command.command_id] = receipt
        if receipt.status == ACCEPTED:
            self._closed_observations[command.observation_id] = "answered"
            self._accepted_command[command.observation_id] = command.command_id
            self.last_answer = (command.observation_id, command.command_id)
            envelope, self.outstanding = self.outstanding, None
            assert self._decision is not None
            self._decision.set_result(command)
        return receipt

    def receipt(self, command_id: str) -> CommandReceipt | None:
        return self._receipts.get(command_id)

    def _judge(self, command: Command) -> CommandReceipt:
        def receipt(status: str, detail: str = "") -> CommandReceipt:
            return CommandReceipt(command.command_id, command.observation_id,
                                  status, detail)

        # 1. closure status first: a command answering a closed observation
        # reports the closure even when its payload is also malformed
        # (protocol taxonomy: expired/stale outrank rejected)
        closed = self._closed_observations.get(command.observation_id)
        if closed == "expired":
            return receipt(EXPIRED, self._expiry_details.get(
                command.observation_id, _EXPIRY_DETAILS["deadline"]))
        if closed is not None:
            return receipt(STALE, f"observation {closed}")
        if self.outstanding is None or command.observation_id != self.outstanding.observation_id:
            return receipt(REJECTED, "unknown_observation")

        # 2. payload validation — types before value rules, so type-confused
        # payloads become teaching rejections instead of server errors
        if command.action is not None and not isinstance(command.action, str):
            return receipt(REJECTED, "action must be a string (an action name "
                                     "from the tool catalog)")
        if command.sleep_ms is not None and (
                isinstance(command.sleep_ms, bool)
                or not isinstance(command.sleep_ms, int)):
            return receipt(REJECTED, "sleep_ms must be an integer number of "
                                     "milliseconds")
        kinds = [bool(command.action), command.sleep_ms is not None, command.noop]
        if sum(kinds) > 1:
            return receipt(REJECTED, "exactly one of action/sleep_ms/noop")
        if command.action is not None and not isinstance(command.args or {}, dict):
            return receipt(REJECTED, "args must be an object")
        if (command.action and self.action_names is not None
                and command.action not in self.action_names):
            return receipt(REJECTED, f"unknown_action:{command.action}")
        if command.sleep_ms is not None and command.sleep_ms <= 0:
            return receipt(REJECTED, "sleep_ms must be positive")

        # 3. the expiry race: the engine's decision timeout cancels the
        # decision future synchronously, but ``expire_outstanding`` only runs
        # when the runner task resumes with CancelledError. A submit landing
        # in that window still sees ``outstanding`` set — it must judge
        # EXPIRED (the engine is recording a timeout noop for this wake), and
        # commit nothing, or the client would hold an ``accepted`` receipt
        # for a decision the engine never took.
        if self._decision is None or self._decision.done():
            return receipt(EXPIRED, _EXPIRY_DETAILS["deadline"])
        return receipt(ACCEPTED)


class RemoteRunner:
    """An async runner whose brain lives on the other side of a mailbox."""

    def __init__(self, mailbox: AgentMailbox, *,
                 envelope_factory: Callable[[Any, int], ObservationEnvelope]):
        self.mailbox = mailbox
        self.envelope_factory = envelope_factory

    async def __call__(self, observation: Any):
        from ..runtime.simulation import Act, Sleep

        envelope = self.envelope_factory(observation, self.mailbox.next_seq())
        self.mailbox.publish(envelope)
        try:
            command = await self.mailbox.wait_decision()
        except asyncio.CancelledError:
            # the engine's decision timeout fired; the observation expires and
            # the engine records a noop for this wake
            self.mailbox.expire_outstanding()
            raise
        if command.action:
            return Act(command.action, dict(command.args or {}))
        if command.sleep_ms is not None:
            return Sleep(command.sleep_ms)
        return None


def envelope_factory_for(run_id: str, agent_id: str, *,
                         briefing_revision: int = 1,
                         deadline_s: float | None = None):
    """Standard observation -> envelope mapping. Works with both Perception
    Observations and DefaultObserver dicts."""

    def build(observation: Any, seq: int) -> ObservationEnvelope:
        obs = observation.to_dict() if hasattr(observation, "to_dict") else dict(observation)
        return ObservationEnvelope(
            run_id=run_id,
            agent_id=agent_id,
            observation_id=f"{agent_id}#{seq}",
            seq=seq,
            sim_time_ms=int(obs.get("time", 0)),
            reason=str(obs.get("reason", "")),
            deadline_unix=(_time.time() + deadline_s) if deadline_s else None,
            briefing_revision=briefing_revision,
            observation=obs,
            text=str(obs.get("text", "")),
            affordances=list(obs.get("tools", [])),
        )

    return build


def install_outcome_bridge(sim, mailboxes: dict[str, AgentMailbox]) -> None:
    """After each wake is adjudicated, copy the engine outcome onto the
    accepted command's receipt (and stamp the ids into the wake record so the
    trace carries the full audit chain)."""

    def on_wake(record) -> None:
        mailbox = mailboxes.get(record.agent)
        if mailbox is None or mailbox.last_answer is None:
            return
        obs_id, command_id = mailbox.last_answer
        record.remote = {"observation_id": obs_id, "command_id": command_id}
        mailbox.record_outcome(record.outcome or "noop")

    sim.on_wake(on_wake)
