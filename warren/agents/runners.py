"""Built-in runners: scripted plans, random tool users, Python policies."""
from __future__ import annotations

from typing import Any, Callable
import random

from ..runtime.simulation import Act, Decision


class ScriptedRunner:
    """Plays a fixed sequence of decisions, one per wake, then idles.
    ``None`` entries wait a wake. The workhorse of acceptance tests."""

    def __init__(self, steps: list[Decision]):
        self.steps = list(steps)

    def __call__(self, _observation: Any) -> Decision:
        return self.steps.pop(0) if self.steps else None


class RandomRunner:
    """Picks a uniformly random valid suggestion from the observation's tools.
    Useful as a smoke-test agent and a chaos monkey."""

    def __init__(self, seed: int = 0, act_probability: float = 0.9):
        self.rng = random.Random(seed)
        self.act_probability = act_probability

    def __call__(self, observation: Any) -> Decision:
        if self.rng.random() > self.act_probability:
            return None
        options: list[Act] = []
        for tool in observation["tools"]:
            for suggestion in tool.get("suggestions", ()):
                options.append(Act(tool["action"], dict(suggestion)))
        if not options:
            return None
        return self.rng.choice(options)


class PolicyRunner:
    """Wraps a plain function ``(observation, memory: dict) -> Decision`` with
    persistent per-agent memory. NPCs are usually one of these."""

    def __init__(self, fn: Callable[[Any, dict], Decision]):
        self.fn = fn
        self.memory: dict[str, Any] = {}

    def __call__(self, observation: Any) -> Decision:
        return self.fn(observation, self.memory)
