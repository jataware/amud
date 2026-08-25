"""Build the pixel-art skin atlas for the viewer.

Cuts 16x16 tiles from the Kenney CC0 roguelike sheets (vendored under
warren/viz/assets/skin_src/), composites paper-doll characters and layered
terrain, and writes:

  warren/viz/assets/skin.png    -- the atlas (16px tiles, packed row-major)
  warren/viz/assets/skin.json   -- theme-key -> {x, y, w, h} (atlas pixels)
  runs/skin_proof.png           -- labeled contact sheet for eyeballing

Theme keys match the scenario themes (``terrain:grass``, ``template:train``,
``id:ash``...). The viewer falls back to emoji for any key not in the atlas,
so partial coverage is always safe.

Usage:  python examples/build_skin.py
"""
from __future__ import annotations

from pathlib import Path
import json

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "warren" / "viz" / "assets" / "skin_src"
OUT = ROOT / "warren" / "viz" / "assets"

STEP = 17  # 16px tile + 1px gutter on every sheet
TILE = 16

MAGENTA = (255, 0, 255)


def load(name: str, *, key_magenta: bool = False) -> Image.Image:
    img = Image.open(SRC / name).convert("RGBA")
    if key_magenta:
        px = img.load()
        for y in range(img.height):
            for x in range(img.width):
                r, g, b, a = px[x, y]
                if (r, g, b) == MAGENTA or (r > 240 and b > 240 and g < 40):
                    px[x, y] = (0, 0, 0, 0)
    return img


ENV = load("env.png")
CHAR = load("char.png")
CITY = load("city.png", key_magenta=True)
INDOOR = load("indoor.png")


def cut(sheet: Image.Image, col: int, row: int, w: int = 1, h: int = 1) -> Image.Image:
    x, y = col * STEP, row * STEP
    return sheet.crop((x, y, x + TILE + (w - 1) * STEP, y + TILE + (h - 1) * STEP))


def over(*imgs: Image.Image) -> Image.Image:
    base = imgs[0].copy()
    for layer in imgs[1:]:
        base.alpha_composite(layer)
    return base


def darken(img: Image.Image, factor: float) -> Image.Image:
    out = img.copy()
    px = out.load()
    for y in range(out.height):
        for x in range(out.width):
            r, g, b, a = px[x, y]
            px[x, y] = (int(r * factor), int(g * factor), int(b * factor), a)
    return out


def person(base, shirt=None, hat=None) -> Image.Image:
    layers = [base]
    if shirt is not None:
        layers.append(shirt)
    if hat is not None:
        layers.append(hat)
    return over(*layers)


# ---------------------------------------------------------------- palette
# (col, row) coordinates refer to the annotated grids in skin_src/grid_*.png
E, C, Y, I = ENV, CHAR, CITY, INDOOR

grass = cut(E, 5, 0)
dirt = cut(E, 6, 0)
water = cut(E, 0, 0)

base_a = cut(C, 0, 0)      # tan skin
base_b = cut(C, 1, 0)      # tan skin, variant
base_fem = cut(C, 0, 9)    # long hair
base_orc = cut(C, 0, 3)    # green orc (Brock)
base_medic = cut(C, 1, 11)  # white-coat figure

shirt_orange = cut(C, 6, 0)
shirt_teal = cut(C, 10, 0)
shirt_teal2 = cut(C, 11, 0)
shirt_tan = cut(C, 13, 0)
shirt_lavender = cut(C, 16, 0)
shirt_red = cut(C, 6, 3)
shirt_green = cut(C, 6, 5)
shirt_gray = cut(C, 12, 5)
shirt_white = cut(C, 15, 4)

cap_brown = cut(C, 20, 0)
cap_gray = cut(C, 24, 4)

rocks_gray = cut(E, 54, 21)
mound_brown = cut(E, 54, 19)

SPRITES: dict[str, Image.Image] = {
    # ---- terrain ----------------------------------------------------
    "terrain:grass": grass,
    "terrain:tall_grass": over(grass, cut(E, 19, 10)),
    "terrain:path": dirt,
    "terrain:tree": over(grass, cut(E, 16, 9)),
    "terrain:water": water,
    "terrain:gym_floor": cut(E, 43, 26),
    "terrain:dirt": cut(Y, 13, 26),
    "terrain:rock": over(cut(Y, 13, 26), rocks_gray),
    "terrain:concrete": cut(E, 3, 25),
    "terrain:street": cut(Y, 11, 19),
    "terrain:kitchen_floor": cut(E, 6, 25),
    "terrain:kitchen_wall": cut(I, 8, 12),
    "terrain:river": water,
    "terrain:bridge": cut(E, 35, 16),
    "terrain:building": cut(Y, 2, 21),
    "terrain:station": cut(Y, 4, 19),
    "terrain:park": grass,
    # ---- people -----------------------------------------------------
    "template:engineer": person(base_b, shirt_orange, cap_brown),
    "template:medic": base_medic,
    "template:coordinator": person(base_a, shirt_teal2),
    "template:worker": person(base_b, shirt_orange),
    "template:citizen": person(base_a, shirt_lavender),
    "template:conductor": person(base_a, shirt_teal, cap_gray),
    "template:cook": person(base_a, shirt_white),
    "id:cook-b": person(base_fem, shirt_white),
    "id:ash": person(base_a, shirt_red),
    "template:trainer": person(base_b, shirt_green),
    "template:gym_leader": person(base_orc, shirt_gray),
    "id:blu": person(base_fem, shirt_teal),
    "template:civilian": person(base_a, shirt_lavender),
    "template:marshal": person(base_b, shirt_red, cap_gray),
    "kind:agent": person(base_a, shirt_tan),
    # ---- fixtures / items -------------------------------------------
    "template:train": cut(Y, 32, 25, w=2),          # orange van, 2 tiles wide
    "template:bridge": cut(E, 45, 18),              # wooden trestle segment
    "template:furnace": cut(E, 54, 7),
    "template:assembler": cut(I, 15, 14),
    "template:iron_node": over(cut(Y, 13, 26), cut(E, 55, 21)),
    "template:coal_node": over(cut(Y, 13, 26), darken(rocks_gray, 0.45)),
    "template:stone_node": over(cut(Y, 13, 26), mound_brown),
    "template:stove": cut(I, 14, 14),
    "template:chop_station": cut(I, 5, 12),
    "template:crate": cut(E, 25, 2),
    "template:window": cut(E, 41, 0),
    "template:toolbox": cut(E, 44, 16),
    "template:toolkit": cut(E, 44, 16),
    "template:cache": cut(E, 25, 2),
    "template:ward": cut(I, 9, 4),
    "template:rubble": rocks_gray,
}


def build() -> None:
    keys = list(SPRITES)
    cols = 8
    # pack: wide sprites take extra columns on their row; simple shelf pack
    placements: dict[str, tuple[int, int, int, int]] = {}
    x = y = row_h = 0
    atlas_w = cols * TILE
    for key in keys:
        img = SPRITES[key]
        if x + img.width > atlas_w:
            x, y = 0, y + row_h
            row_h = 0
        placements[key] = (x, y, img.width, img.height)
        x += img.width
        row_h = max(row_h, img.height)
    atlas_h = y + row_h
    atlas = Image.new("RGBA", (atlas_w, atlas_h), (0, 0, 0, 0))
    for key, (px, py, _, _) in placements.items():
        atlas.paste(SPRITES[key], (px, py))
    atlas.save(OUT / "skin.png")
    (OUT / "skin.json").write_text(json.dumps(
        {"tile": TILE, "map": {k: list(v) for k, v in placements.items()}},
        indent=1))

    # -------- proof sheet: 4x scale, labeled, checkered background
    scale, pad, label_h = 4, 6, 14
    cell_w = TILE * 2 * scale + pad  # widest sprite is 2 tiles
    cell_h = TILE * scale + label_h + pad
    pcols = 6
    prows = (len(keys) + pcols - 1) // pcols
    proof = Image.new("RGBA", (pcols * cell_w + pad, prows * cell_h + pad), (24, 26, 34, 255))
    draw = ImageDraw.Draw(proof)
    for i, key in enumerate(keys):
        img = SPRITES[key]
        cx = pad + (i % pcols) * cell_w
        cy = pad + (i // pcols) * cell_h
        for qy in range(0, TILE * scale, 8):  # checker under sprite
            for qx in range(0, img.width * scale, 8):
                if (qx // 8 + qy // 8) % 2 == 0:
                    draw.rectangle([cx + qx, cy + qy, cx + qx + 7, cy + qy + 7],
                                   fill=(40, 44, 56, 255))
        big = img.resize((img.width * scale, img.height * scale), Image.NEAREST)
        proof.alpha_composite(big, (cx, cy))
        draw.text((cx, cy + TILE * scale + 2), key, fill=(220, 226, 240, 255))
    runs = ROOT / "runs"
    runs.mkdir(exist_ok=True)
    proof.save(runs / "skin_proof.png")
    print(f"atlas   {atlas.size[0]}x{atlas.size[1]}  ({len(keys)} sprites) -> {OUT / 'skin.png'}")
    print(f"proof   -> {runs / 'skin_proof.png'}")


if __name__ == "__main__":
    build()
