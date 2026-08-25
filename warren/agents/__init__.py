"""Agent runners: the things that turn observations into decisions.

A runner is any callable ``(observation) -> Act | Sleep | None`` — sync or
async. LLM scaffolds live behind the same interface (see examples/).
"""
from .runners import PolicyRunner, RandomRunner, ScriptedRunner

__all__ = ["PolicyRunner", "RandomRunner", "ScriptedRunner"]
