"""Mechanics packs: reusable bundles of components + actions + processes.

A pack is plain scenario-level code that happens to ship with the library —
the kernel knows nothing about it. Scenarios compose packs and add local
verbs; the authoring layer merges them.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from ..core.actions import ActionSchema
from ..core.world import World
from ..perception.theme import Glyph
from ..runtime.processes import Process


@dataclass
class Pack:
    name: str
    actions: list[ActionSchema] = field(default_factory=list)
    processes: list[Process] = field(default_factory=list)
    glyphs: dict[str, Glyph] = field(default_factory=dict)
    on_build: Callable[[World], None] | None = None  # world fix-ups after build
