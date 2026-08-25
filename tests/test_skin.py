"""Skin packs: manifest normalization, resolution, and export embedding."""
from pathlib import Path

import pytest

from warren.viz import export_html, load_pack, resolve_pack
from warren.viz.skin import SkinError

PACK = Path(__file__).resolve().parents[1] / "scenarios" / "skins" / "overcooked_lite"

# a 1x1 transparent png
PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
    "0000000d49444154789c626001000000ffff03000006000557bfabd40000000049454e44ae426082")


def write_pack(tmp_path, manifest: str) -> Path:
    pack = tmp_path / "pack"
    (pack / "sheets").mkdir(parents=True)
    (pack / "sheets" / "s.png").write_bytes(PNG)
    (pack / "skin.toml").write_text(manifest)
    return pack


def test_overcooked_pack_loads():
    pack = load_pack(PACK)
    assert pack["tile"] == 16
    assert set(pack["sheets"]) == {"tiles", "chef_red", "chef_cyan"}
    assert pack["sheets"]["tiles"].startswith("data:image/png;base64,")
    floor = pack["terrain"]["kitchen_floor"]
    assert floor["pattern"] == "checker" and len(floor["variants"]) == 2
    cook = pack["entities"]["template:cook"]
    assert cook["w"] == 32 and cook["h"] == 32
    # whole-row anims expand to one entry per direction, frames in px
    assert cook["anims"]["walk_e"]["frames"] == [[0, 64], [32, 64], [64, 64], [96, 64]]
    # statics normalize to a single-frame idle_s
    stove = pack["entities"]["template:stove"]
    assert stove["anims"]["idle_s"]["frames"] == [[0, 32]] and stove["h"] == 32


def test_normalization_and_errors(tmp_path):
    pack = write_pack(tmp_path, """
[pack]
tile = 8
[sheets.s]
file = "sheets/s.png"
[terrain.mud]
sheet = "s"
variants = [[1, 2]]
[entity."template:rock"]
sheet = "s"
px = [3, 4, 8, 16]
""")
    out = load_pack(pack)
    assert out["terrain"]["mud"]["variants"] == [[8, 16]]      # tile units -> px
    rock = out["entities"]["template:rock"]
    assert rock["w"] == 8 and rock["h"] == 16
    assert rock["anims"]["idle_s"]["frames"] == [[3, 4]]       # px rect kept verbatim

    with pytest.raises(SkinError, match="declare it"):
        load_pack(write_pack(tmp_path / "a", """
[pack]
tile = 8
[terrain.mud]
sheet = "nope"
variants = [[0, 0]]
"""))
    with pytest.raises(SkinError, match="no sprite"):
        load_pack(write_pack(tmp_path / "b", """
[sheets.s]
file = "sheets/s.png"
[entity."template:x"]
sheet = "s"
"""))


def test_resolve_pack(tmp_path):
    assert resolve_pack("overcooked_lite", root=PACK.parents[2]) == PACK
    assert resolve_pack(PACK) == PACK
    assert resolve_pack("no_such_pack", root=tmp_path) is None


def test_export_embeds_pack(tmp_path):
    records = [{"kind": "header", "scenario": "t", "meta": {"skin": str(PACK)}},
               {"kind": "genesis", "world": {"entities": [], "relations": []}}]
    out = export_html(records, tmp_path / "t.html")
    text = out.read_text()
    assert "window.WARREN_SKIN_PACK = {" in text and "walk_e" in text

    # unresolvable skin ref degrades to an unskinned page, not an error
    records[0]["meta"]["skin"] = "missing_pack"
    text = export_html(records, tmp_path / "t2.html").read_text()
    assert "window.WARREN_SKIN_PACK = {" not in text


def test_scenario_declares_skin():
    from scenarios.overcooked_lite import build_scenario
    assert build_scenario().meta["skin"] == "overcooked_lite"
