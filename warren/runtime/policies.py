"""Temporal execution policies.

The engine defines what actions do; a policy defines when agents are asked to
think. The same scenario runs under any policy. Policies only schedule wakes —
the simulation owns the queue, batching, and causality barriers.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol
import random


class SimHandle(Protocol):  # pragma: no cover - interface
    time: int

    def alive_agents(self) -> list[str]: ...
    def schedule_wake(self, agent_id: str, time: int, reason: str) -> None: ...
    def policy_rng(self, key: str) -> random.Random: ...


class Policy(Protocol):  # pragma: no cover - interface
    name: str

    def start(self, sim: SimHandle) -> None: ...
    def window_ms(self, sim: SimHandle, start_time: int) -> int: ...
    def on_batch_closed(self, sim: SimHandle, time: int) -> None: ...
    def on_agent_idle(self, sim: SimHandle, agent_id: str, time: int, reason: str) -> None: ...
    def on_action_complete(self, sim: SimHandle, agent_id: str, time: int, status: str) -> None: ...
    def on_message(self, sim: SimHandle, recipient: str, time: int) -> None: ...


@dataclass(frozen=True)
class EventDriven:
    """Agents wake on action completion, message arrival, and heartbeats."""

    heartbeat_ms: int = 10_000
    batch_window_ms: int = 250
    reaction_ms: int = 1
    rejection_ms: int = 400  # slower re-ask after a rejection; prevents spin loops
    wake_on_message: bool = True
    name: str = "event_driven"

    def start(self, sim: SimHandle) -> None:
        for agent_id in sim.alive_agents():
            sim.schedule_wake(agent_id, 0, "start")

    def window_ms(self, sim: SimHandle, start_time: int) -> int:
        return self.batch_window_ms

    def on_batch_closed(self, sim: SimHandle, time: int) -> None:
        return None

    def on_agent_idle(self, sim: SimHandle, agent_id: str, time: int, reason: str) -> None:
        sim.schedule_wake(agent_id, time + self.heartbeat_ms, "heartbeat")

    def on_action_complete(self, sim: SimHandle, agent_id: str, time: int, status: str) -> None:
        delay = self.rejection_ms if status == "rejected" else self.reaction_ms
        sim.schedule_wake(agent_id, time + delay, f"action_{status}")

    def on_message(self, sim: SimHandle, recipient: str, time: int) -> None:
        if self.wake_on_message:
            sim.schedule_wake(recipient, time, "message")


@dataclass(frozen=True)
class BulkSynchronous:
    """All live agents wake together at fixed barriers."""

    step_ms: int = 1_000
    name: str = "bulk_synchronous"

    def start(self, sim: SimHandle) -> None:
        for agent_id in sim.alive_agents():
            sim.schedule_wake(agent_id, 0, "barrier")

    def window_ms(self, sim: SimHandle, start_time: int) -> int:
        return 1

    def on_batch_closed(self, sim: SimHandle, time: int) -> None:
        for agent_id in sim.alive_agents():
            sim.schedule_wake(agent_id, time + self.step_ms, "barrier")

    def on_agent_idle(self, sim, agent_id, time, reason) -> None:
        return None

    def on_action_complete(self, sim, agent_id, time, status) -> None:
        return None

    def on_message(self, sim, recipient, time) -> None:
        return None


@dataclass(frozen=True)
class RandomSubset:
    """A seeded random subset of agents wakes each step."""

    step_ms: int = 1_000
    batch_size: int = 1
    wake_on_message: bool = False
    name: str = "random_subset"

    def start(self, sim: SimHandle) -> None:
        self._sample(sim, 0)

    def window_ms(self, sim, start_time) -> int:
        return 1

    def on_batch_closed(self, sim: SimHandle, time: int) -> None:
        self._sample(sim, time + self.step_ms)

    def on_agent_idle(self, sim, agent_id, time, reason) -> None:
        return None

    def on_action_complete(self, sim, agent_id, time, status) -> None:
        return None

    def on_message(self, sim: SimHandle, recipient: str, time: int) -> None:
        if self.wake_on_message:
            sim.schedule_wake(recipient, time, "message")

    def _sample(self, sim: SimHandle, time: int) -> None:
        agents = sim.alive_agents()
        if not agents:
            return
        rng = sim.policy_rng(f"{self.name}|{time}")
        rng.shuffle(agents)
        for agent_id in sorted(agents[: max(1, self.batch_size)]):
            sim.schedule_wake(agent_id, time, "sample")


@dataclass
class RandomSequential:
    """One agent at a time, in seeded shuffled cycles."""

    step_ms: int = 1
    name: str = "random_sequential"
    _order: list[str] = field(default_factory=list, init=False, repr=False)

    def start(self, sim: SimHandle) -> None:
        # one policy object may drive several simulations; leftover cycle
        # order from a previous run must not leak into this one
        self._order = []
        self._next(sim, 0)

    def window_ms(self, sim, start_time) -> int:
        return 1

    def on_batch_closed(self, sim: SimHandle, time: int) -> None:
        self._next(sim, time + self.step_ms)

    def on_agent_idle(self, sim, agent_id, time, reason) -> None:
        return None

    def on_action_complete(self, sim, agent_id, time, status) -> None:
        return None

    def on_message(self, sim, recipient, time) -> None:
        return None

    def _next(self, sim: SimHandle, time: int) -> None:
        alive = set(sim.alive_agents())
        while self._order and self._order[0] not in alive:
            self._order.pop(0)
        if not self._order:
            self._order = sorted(alive)
            sim.policy_rng(f"{self.name}|cycle|{time}").shuffle(self._order)
        if self._order:
            sim.schedule_wake(self._order.pop(0), time, "turn")


@dataclass(frozen=True)
class RateDriven:
    """Each agent wakes on an independent stochastic clock."""

    mean_interval_ms: int = 1_000
    min_interval_ms: int = 1
    wake_on_message: bool = True
    name: str = "rate_driven"

    def start(self, sim: SimHandle) -> None:
        for agent_id in sim.alive_agents():
            sim.schedule_wake(agent_id, 0, "rate")

    def window_ms(self, sim, start_time) -> int:
        return 1

    def on_batch_closed(self, sim, time) -> None:
        return None

    def on_agent_idle(self, sim: SimHandle, agent_id: str, time: int, reason: str) -> None:
        self._reschedule(sim, agent_id, time)

    def on_action_complete(self, sim: SimHandle, agent_id: str, time: int, status: str) -> None:
        self._reschedule(sim, agent_id, time)

    def on_message(self, sim: SimHandle, recipient: str, time: int) -> None:
        if self.wake_on_message:
            sim.schedule_wake(recipient, time, "message")

    def _reschedule(self, sim: SimHandle, agent_id: str, time: int) -> None:
        rng = sim.policy_rng(f"{self.name}|{agent_id}|{time}")
        interval = int(rng.expovariate(1 / max(1, self.mean_interval_ms)))
        sim.schedule_wake(agent_id, time + max(self.min_interval_ms, interval), "rate")
