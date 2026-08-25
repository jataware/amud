"""Remote agent control: mailboxes bridging the engine to the wire protocol.

``RemoteRunner`` looks like an ordinary async runner to the Simulation; the
``AgentMailbox`` behind it holds the one outstanding observation, settles
command acceptance exactly once, and hands out deterministic receipts for
duplicates, stale answers, and expiries. No HTTP here — the transport layer
(warren.serve) and tests drive mailboxes directly.
"""
from .briefing import build_briefing, build_manifest, build_tool_catalog
from .mailbox import (AgentMailbox, RemoteRunner, RunEnded, envelope_factory_for,
                      install_outcome_bridge)

__all__ = [
    "AgentMailbox",
    "RemoteRunner",
    "RunEnded",
    "install_outcome_bridge",
    "envelope_factory_for",
    "build_briefing",
    "build_manifest",
    "build_tool_catalog",
]
