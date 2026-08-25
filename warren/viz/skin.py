"""Scenario skin packs: data-only visual attachments for the viewer.

A skin pack turns the abstract MUD world into a specific game's look —
animated characters, real tiles, dressed-up stations — without the
simulation ever knowing. A pack is a directory:

    skin.toml       manifest mapping theme keys to sprites/animations
    sheets/*.png    sprite sheets the manifest references

Scenarios attach one with ``ScenarioDef.skin("overcooked_lite")``; the ref
travels in the trace header and ``export_html`` inlines the resolved pack
into the single-file viewer as ``window.WARREN_SKIN_PACK``. Packs are pure
data: they contain no code, and every theme key missing from the pack falls
back to the global pixel skin, then the emoji theme — partial coverage is
always safe.

Manifest format (all sections optional)::

    [pack]
    tile = 16                  # native px of one world tile in this pack
    background = "#171310"     # viewer stage color

    [sheets.chars]
    file = "sheets/chars.png"

    # -- terrain: keys match `terrain:<name>` theme keys ------------------
    [terrain.kitchen_floor]
    sheet = "tiles"
    variants = [[0, 0], [1, 0]]   # frame coords, in tile units
    pattern = "checker"           # "checker" (by grid parity) or "hash"

    # -- entities: keys use theme precedence id: > template: > kind: ------
    [entity."template:cook"]
    sheet = "chars"
    frame = [32, 32]              # frame size px (default: tile x tile)
    anchor = [0.5, 0.78]          # sprite anchor in frame units
    scale = 1.2                   # display multiplier (1 = frame at natural
                                  # size relative to the pack's tile grid)
    # whole-row animations: dirs name the sheet row per facing (s/e/n/w),
    # cols pick the frame columns within that row
    anims.idle = { dirs = { s = 0, e = 2, n = 4, w = 6 }, cols = [0, 1], fps = 2 }
    anims.walk = { dirs = { s = 0, e = 2, n = 4, w = 6 }, cols = [0, 1, 2, 3], fps = 9 }

    [entity."template:stove"]
    sheet = "tiles"
    frame = [16, 32]              # static sprite: one frame
    at = [5, 0]                   # frame coords (col, row) in frame units
    # ...or an explicit pixel rect instead of at/frame: px = [80, 0, 16, 32]

The loader normalizes everything into one shape the viewer consumes: every
entity ends up with an ``anims`` table of ``{frames: [[x, y], ...], fps}``
in sheet pixels (statics become a single-frame ``idle_s``), and terrain
variants become pixel offsets.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any
import base64
import json
import tomllib

PACK_VERSION = 1
DIRS = ("s", "e", "n", "w")


class SkinError(ValueError):
    """Raised for malformed packs with an actionable message."""


def resolve_pack(ref: str | Path, *, root: str | Path | None = None) -> Path | None:
    """Find a pack directory for ``ref``: a path as given, or a named pack
    under ``<root>/scenarios/skins/`` or ``<root>/skins/`` (root defaults to
    the current directory). Returns None when nothing matches — exporting
    then simply proceeds unskinned."""
    root = Path(root) if root is not None else Path.cwd()
    candidates = [
        Path(ref),
        root / ref,
        root / "scenarios" / "skins" / str(ref),
        root / "skins" / str(ref),
    ]
    for candidate in candidates:
        if (candidate / "skin.toml").is_file():
            return candidate
    return None


def load_pack(pack_dir: str | Path) -> dict[str, Any]:
    """Load and normalize a pack directory into the viewer's JSON shape,
    with sheets inlined as data URIs."""
    pack_dir = Path(pack_dir)
    manifest_path = pack_dir / "skin.toml"
    if not manifest_path.is_file():
        raise SkinError(f"skin pack {pack_dir} has no skin.toml")
    manifest = tomllib.loads(manifest_path.read_text())

    meta = manifest.get("pack", {})
    tile = int(meta.get("tile", 16))
    out: dict[str, Any] = {"v": PACK_VERSION, "tile": tile,
                           "sheets": {}, "terrain": {}, "entities": {}}
    if meta.get("background"):
        out["background"] = str(meta["background"])

    for name, spec in manifest.get("sheets", {}).items():
        path = pack_dir / spec["file"]
        if not path.is_file():
            raise SkinError(f"{manifest_path}: sheet {name!r} file {spec['file']!r} "
                            f"not found under {pack_dir}")
        out["sheets"][name] = ("data:image/png;base64," +
                               base64.b64encode(path.read_bytes()).decode())

    for terrain, spec in manifest.get("terrain", {}).items():
        sheet = _sheet_of(spec, out, f"terrain.{terrain}", manifest_path)
        variants = spec.get("variants") or ([spec["at"]] if "at" in spec else None)
        if not variants:
            raise SkinError(f"{manifest_path}: terrain.{terrain} needs variants=[[c,r],..]")
        out["terrain"][terrain] = {
            "sheet": sheet,
            "px": tile,
            "pattern": spec.get("pattern", "hash"),
            "variants": [[int(c) * tile, int(r) * tile] for c, r in variants],
        }

    for key, spec in manifest.get("entity", {}).items():
        out["entities"][key] = _entity(key, spec, out, tile, manifest_path)

    return out


def pack_js(pack: dict[str, Any]) -> str:
    """The pack as a viewer bootstrap statement."""
    return ("window.WARREN_SKIN_PACK = " +
            json.dumps(pack, separators=(",", ":")).replace("</", "<\\/") + ";")


# ------------------------------------------------------------------ helpers
def _sheet_of(spec: dict, out: dict, where: str, manifest_path: Path) -> str:
    sheet = spec.get("sheet")
    if sheet not in out["sheets"]:
        raise SkinError(f"{manifest_path}: {where} references sheet {sheet!r}; declare it "
                        f"under [sheets.{sheet}] first")
    return sheet


def _entity(key: str, spec: dict, out: dict, tile: int, manifest_path: Path) -> dict:
    # sheets= lists alternates sharing one layout; each entity id hashes to
    # one in the viewer — crowd variety without per-id manifest entries
    names = spec.get("sheets") or [spec.get("sheet")]
    sheets = [_sheet_of({"sheet": name}, out, f'entity."{key}"', manifest_path)
              for name in names]
    fw, fh = (int(v) for v in spec.get("frame", (tile, tile)))
    entity: dict[str, Any] = {
        "sheets": sheets, "w": fw, "h": fh,
        "anchor": [float(v) for v in spec.get("anchor", (0.5, 0.62))],
        "scale": float(spec.get("scale", 1.0)),
        "anims": {},
    }
    for name, anim in spec.get("anims", {}).items():
        fps = float(anim.get("fps", 6))
        if "dirs" in anim:  # whole-row form: one row per facing
            cols = anim.get("cols", [0])
            for d, row in anim["dirs"].items():
                if d not in DIRS:
                    raise SkinError(f"{manifest_path}: entity.\"{key}\" anim {name!r} "
                                    f"direction {d!r} must be one of {DIRS}")
                entity["anims"][f"{name}_{d}"] = {
                    "frames": [[int(c) * fw, int(row) * fh] for c in cols], "fps": fps}
        elif "frames" in anim:  # explicit frame list, coords in frame units
            suffix = "" if name.endswith(tuple(f"_{d}" for d in DIRS)) else "_s"
            entity["anims"][name + suffix] = {
                "frames": [[int(c) * fw, int(r) * fh] for c, r in anim["frames"]],
                "fps": fps}
        else:
            raise SkinError(f"{manifest_path}: entity.\"{key}\" anim {name!r} needs "
                            f"either dirs= (whole-row) or frames= (explicit)")
    if "px" in spec:  # static sprite as an explicit pixel rect
        x, y, w, h = (int(v) for v in spec["px"])
        entity.update(w=w, h=h)
        entity["anims"]["idle_s"] = {"frames": [[x, y]], "fps": 1}
    elif "at" in spec:  # static sprite in frame units
        c, r = (int(v) for v in spec["at"])
        entity["anims"]["idle_s"] = {"frames": [[c * fw, r * fh]], "fps": 1}
    if not entity["anims"]:
        raise SkinError(f"{manifest_path}: entity.\"{key}\" defines no sprite; give it "
                        f"anims=..., at=[c,r], or px=[x,y,w,h]")
    return entity
