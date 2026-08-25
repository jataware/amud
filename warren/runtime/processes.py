"""Scheduled world dynamics.

A process is scenario-owned behavior that runs on the *simulated* clock —
fires spreading, furnaces smelting, NPC spawns — so the same scenario behaves
identically under every temporal policy (unlike per-round rules, which couple
dynamics to the scheduler).

``fn(world, time, rng)`` may return:
- a ``Delta`` (applied as a system event),
- a list of ``Action`` (adjudicated through the engine like any actor's),
- an iterable mixing both, or ``None``.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable
import random

from ..core.world import World


@dataclass(frozen=True)
class Process:
    name: str
    every_ms: int
    fn: Callable[[World, int, random.Random], Any]
    start_ms: int | None = None  # first tick; defaults to every_ms
    stop_when: Callable[[World], bool] | None = None

    def __post_init__(self) -> None:
        # every_ms=0 would reschedule at time+0 and spin the drain loop forever
        if self.every_ms < 1:
            raise ValueError(f"process {self.name!r}: every_ms must be >= 1, "
                             f"got {self.every_ms}")

    def first_tick(self) -> int:
        return self.every_ms if self.start_ms is None else self.start_ms
