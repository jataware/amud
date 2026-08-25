"""Protocol v0 data models.

Rules of the road (see docs/protocol.md for the full contract):

- **Structured data is authoritative.** ``ObservationEnvelope.observation``
  is the wire truth; ``text`` is a rendered convenience.
- **One unanswered observation per agent.** A new envelope supersedes the
  old one; commands answering a superseded/expired observation get a
  deterministic non-accepted receipt.
- **Delivery is at-least-once; acceptance is exactly-once.** The client may
  see the same envelope twice (reconnect/redelivery); the server
  deduplicates commands by ``command_id`` and replays the original receipt.
"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Any

PROTOCOL_VERSION = "warren-agent/0"

# receipt statuses (acceptance stage)
ACCEPTED = "accepted"        # command consumed; decision entered the engine
DUPLICATE = "duplicate"      # command_id seen before; original receipt replayed
REJECTED = "rejected"        # malformed / failed protocol validation
STALE = "stale"              # answers an observation that has been superseded
EXPIRED = "expired"          # answers an observation whose deadline passed

# outcome stages (reported on the receipt after adjudication)
OUTCOME_PENDING = "pending"


def _clean(payload: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in payload.items() if value is not None}


@dataclass(frozen=True)
class ScenarioManifest:
    """Identity of the environment a client is connecting to."""

    protocol: str
    scenario: str
    engine_version: str
    obs_version: str
    seed: int
    params: dict[str, Any]
    ruleset_hash: str            # hash over action schemas + goals + spaces
    desc: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "ScenarioManifest":
        return cls(**payload)


@dataclass(frozen=True)
class ToolCatalogEntry:
    """Static, provider-neutral description of one action. Dynamic
    availability/candidates live in the envelope's affordances instead."""

    name: str
    description: str
    input_schema: dict[str, Any]     # JSON Schema object: properties/required
    lane: str = "body"
    durative: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "ToolCatalogEntry":
        return cls(**payload)


@dataclass(frozen=True)
class AgentBriefing:
    """Stable, versioned context delivered once at claim time.

    Everything an agent should know *before* its first observation: who it
    is, what it wants, how the world works. Audience-scoped — never contains
    other agents' private objectives.
    """

    briefing_id: str             # "<run>/<agent>"
    revision: int
    content_hash: str            # sha256 of the canonical content
    agent_id: str
    role: str                    # template
    name: str
    scenario: str
    premise: str                 # scenario description
    objectives: list[dict[str, Any]]      # this agent's goal views
    tool_catalog: list[dict[str, Any]]    # ToolCatalogEntry dicts
    conventions: dict[str, Any]           # spatial naming, visibility rules, budgets
    notes: str = ""              # scenario-authored role text (s.brief)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "AgentBriefing":
        return cls(**payload)


@dataclass(frozen=True)
class ObservationEnvelope:
    """One wake, addressed to one agent. Immutable once published."""

    run_id: str
    agent_id: str
    observation_id: str          # "<agent>#<n>", monotonic per agent
    seq: int                     # the <n>, for cursors
    sim_time_ms: int
    reason: str
    deadline_unix: float | None  # wall-clock; None = no expiry
    briefing_revision: int
    observation: dict[str, Any]  # authoritative structured observation
    text: str                    # rendered convenience
    affordances: list[dict[str, Any]]     # dynamic tool_view snapshots

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "ObservationEnvelope":
        return cls(**payload)


@dataclass(frozen=True)
class Command:
    """The client's answer to one observation. Exactly one of the decision
    forms is used: act (action+args), sleep_ms, or noop."""

    command_id: str
    observation_id: str
    action: str | None = None
    args: dict[str, Any] | None = None
    sleep_ms: int | None = None
    noop: bool = False

    def to_dict(self) -> dict[str, Any]:
        return _clean(asdict(self))

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "Command":
        command_id = payload["command_id"]
        observation_id = payload["observation_id"]
        # ids are the dedup/addressing keys: a non-string id cannot be
        # deduplicated, so the request is malformed (the transport maps this
        # TypeError to 422 rather than a server error)
        if not isinstance(command_id, str) or not isinstance(observation_id, str):
            raise TypeError("command_id and observation_id must be strings")
        return cls(
            command_id=command_id,
            observation_id=observation_id,
            action=payload.get("action"),
            args=payload.get("args"),
            sleep_ms=payload.get("sleep_ms"),
            noop=bool(payload.get("noop", False)),
        )

    def kind(self) -> str:
        if self.action:
            return "act"
        if self.sleep_ms is not None:
            return "sleep"
        return "noop"


@dataclass
class CommandReceipt:
    """Acceptance is settled immediately and never changes; ``outcome`` is
    filled in after adjudication (accepted commands only)."""

    command_id: str
    observation_id: str
    status: str                  # accepted | duplicate | rejected | stale | expired
    detail: str = ""
    outcome: str = OUTCOME_PENDING   # pending | engine status (accepted/rejected/…) | noop
    outcome_reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "CommandReceipt":
        return cls(**payload)
