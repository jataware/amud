"""Scenario theme: how templates/terrains/kinds render.

One glyph table drives both the text minimap (``char``) and the PixiJS viewer
(``sprite`` emoji + ``color``). Lookup precedence: entity id > template >
kind, and terrain names for tiles.
"""
from __future__ import annotations

from dataclasses import dataclass

from ..core.world import Entity


@dataclass(frozen=True)
class Glyph:
    sprite: str = ""      # emoji for the viewer
    char: str = "?"       # single ascii char for text minimaps
    color: str = ""       # hex tile/chip tint for the viewer


DEFAULT_GLYPHS: dict[str, Glyph] = {
    "kind:agent": Glyph("🙂", "a", "#e8c468"),
    "kind:item": Glyph("📦", "i", "#5ed3f0"),
    "kind:fixture": Glyph("🏗️", "#", "#a99cf0"),
    "kind:vehicle": Glyph("🚃", "V", "#f0975e"),
    "kind:place": Glyph("", ".", "#20304a"),
}


class Theme:
    def __init__(self, glyphs: dict[str, Glyph] | None = None):
        self.glyphs = dict(DEFAULT_GLYPHS)
        if glyphs:
            self.glyphs.update(glyphs)

    def for_entity(self, entity: Entity) -> Glyph:
        for key in (f"id:{entity.id}", f"template:{entity.template}", f"kind:{entity.kind}"):
            glyph = self.glyphs.get(key)
            if glyph is not None:
                return glyph
        return Glyph()

    def for_terrain(self, terrain: str) -> Glyph:
        return self.glyphs.get(f"terrain:{terrain}", Glyph(char="."))

    def to_json(self) -> dict[str, dict[str, str]]:
        return {
            key: {"sprite": g.sprite, "char": g.char, "color": g.color}
            for key, g in sorted(self.glyphs.items())
        }
