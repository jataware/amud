"""Run-store interface: the transactional state behind the control plane.

Claims, leases, and command receipts need exactly-once semantics that must
survive more than a request handler's stack frame. This module defines the
interface and the in-memory implementation used by the embedded server; a
SQLite/WAL implementation is the intended next step for durable deployments
(same interface, same tests).

Leases expire: every authenticated touch (claim/validate) refreshes a TTL,
and past it the agent is reclaimable by anyone — a client that crashed
without persisting its token no longer orphans the agent forever. Explicit
release (authenticated by the lease token) frees the agent immediately.
"""
from __future__ import annotations

import secrets
import time
from typing import Callable


class LeaseConflict(Exception):
    pass


class RunStore:
    """Interface. All methods are synchronous and must be atomic per call."""

    def claim(self, run_id: str, agent_id: str, *, lease: str | None = None) -> str:
        raise NotImplementedError

    def lease_of(self, run_id: str, agent_id: str) -> str | None:
        raise NotImplementedError

    def validate(self, run_id: str, agent_id: str, lease: str) -> bool:
        raise NotImplementedError

    def release(self, run_id: str, agent_id: str, lease: str) -> None:
        raise NotImplementedError


DEFAULT_LEASE_TTL_S = 300.0


class InMemoryRunStore(RunStore):
    def __init__(self, *, ttl_s: float = DEFAULT_LEASE_TTL_S,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.ttl_s = ttl_s
        self._clock = clock
        self._leases: dict[tuple[str, str], tuple[str, float]] = {}  # key -> (token, expires_at)

    def _current(self, key: tuple[str, str]) -> str | None:
        """The live token for ``key``, reaping it if the TTL has lapsed."""
        entry = self._leases.get(key)
        if entry is None:
            return None
        token, expires_at = entry
        if self._clock() >= expires_at:
            del self._leases[key]
            return None
        return token

    def _refresh(self, key: tuple[str, str], token: str) -> None:
        self._leases[key] = (token, self._clock() + self.ttl_s)

    def claim(self, run_id: str, agent_id: str, *, lease: str | None = None) -> str:
        key = (run_id, agent_id)
        current = self._current(key)
        if current is None:
            token = lease or f"l-{secrets.token_hex(8)}"
            self._refresh(key, token)
            return token
        if lease is not None and lease == current:
            self._refresh(key, current)   # idempotent re-claim after reconnect
            return current
        raise LeaseConflict(f"{agent_id} is already claimed")

    def lease_of(self, run_id: str, agent_id: str) -> str | None:
        return self._current((run_id, agent_id))

    def validate(self, run_id: str, agent_id: str, lease: str) -> bool:
        key = (run_id, agent_id)
        current = self._current(key)
        if current is None or current != lease:
            return False
        self._refresh(key, current)       # any authenticated activity renews
        return True

    def release(self, run_id: str, agent_id: str, lease: str) -> None:
        key = (run_id, agent_id)
        if self._current(key) == lease:
            del self._leases[key]
