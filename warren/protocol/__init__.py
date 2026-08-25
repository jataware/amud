"""warren-agent/0 — the agent-facing wire protocol.

Plain dataclasses with dict round-tripping; no engine imports. Both the
server (warren.remote / warren.serve) and the client (warren.client) depend
on this module and nothing heavier. See docs/protocol.md for the state
machine and worked JSON examples.
"""
from .models import (
    PROTOCOL_VERSION,
    AgentBriefing,
    Command,
    CommandReceipt,
    ObservationEnvelope,
    ScenarioManifest,
    ToolCatalogEntry,
)

__all__ = [
    "PROTOCOL_VERSION",
    "AgentBriefing",
    "Command",
    "CommandReceipt",
    "ObservationEnvelope",
    "ScenarioManifest",
    "ToolCatalogEntry",
]
