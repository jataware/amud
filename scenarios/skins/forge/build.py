"""Compose the forge skin pack sheets (six-zone industrial theater).

Terrain and fixture tiles are cut from the vendored Kenney CC0 sheets
(warren/viz/assets/skin_src/); characters are Shade's CC0 Puny sheets
(vendored under src/). Writes sheets/tiles.png, copies character sheets, and
drops proof.png.

Usage:  python scenarios/skins/forge/build.py
"""
from __future__ import annotations

from pathlib import Path
import shutil

from PIL import Image, ImageDraw

PACK = Path(__file__).resolve().parent
ROOT = PACK.parents[2]
KENNEY = ROOT / "warren" / "viz" / "assets" / "skin_src"

STEP = 17
TILE = 16
MAGENTA = (255, 0, 255)

ENV = Image.open(KENNEY / "env.png").convert("RGBA")
CITY = Image.open(KENNEY / "city.png").convert("RGBA")
INDOOR = Image.open(KENNEY / "indoor.png").convert("RGBA")


def keyed(img: Image.Image) -> Image.Image:
    px = img.load()
    for y in range(img.height):
        for x in range(img.width):
            r, g, b, a = px[x, y]
            if (r, g, b) == MAGENTA or (r > 240 and b > 240 and g < 40):
                px[x, y] = (0, 0, 0, 0)
    return img


def cut(sheet: Image.Image, col: int, row: int) -> Image.Image:
    x, y = col * STEP, row * STEP
    return keyed(sheet.crop((x, y, x + TILE, y + TILE)))


def over(base: Image.Image, layer: Image.Image, at: tuple[int, int] = (0, 0)) -> Image.Image:
    out = base.copy()
    out.alpha_composite(layer, at)
    return out


def shaded(img: Image.Image, factor: float) -> Image.Image:
    out = img.copy()
    px = out.load()
    for y in range(out.height):
        for x in range(out.width):
            r, g, b, a = px[x, y]
            px[x, y] = (int(r * factor), int(g * factor), int(b * factor), a)
    return out


# ------------------------------------------------------------------ terrain
dirt = cut(ENV, 6, 24) if False else cut(CITY, 4, 24)   # brown gravel
dirt_b = shaded(dirt, 0.94)
road = cut(CITY, 11, 19)
road_b = cut(CITY, 10, 20)
rock_base = shaded(dirt, 0.72)
rock = over(rock_base, cut(ENV, 54, 21))                 # gray boulders on dark ground
grass = cut(CITY, 0, 24)
trees = over(grass, cut(CITY, 33, 11))
water = cut(ENV, 0, 0)
span = cut(ENV, 8, 3)                                    # wooden deck
roof_a, roof_b, roof_c = cut(CITY, 9, 1), cut(CITY, 25, 1), cut(CITY, 1, 1)

# ----------------------------------------------------------------- fixtures
vein = over(shaded(dirt, 0.85), cut(ENV, 55, 21))        # pale ore boulders
seam = over(shaded(dirt, 0.85), shaded(cut(ENV, 54, 21), 0.45))
pit = over(shaded(dirt, 0.85), cut(ENV, 54, 19))         # yellow-brown mound
depot = cut(ENV, 25, 0)                                  # wooden crate
truck = Image.new("RGBA", (48, 32), (0, 0, 0, 0))        # stitched orange sedan
_car = Image.new("RGBA", (48, 32), (0, 0, 0, 0))
for i, col in enumerate((31, 32, 33)):
    for j, row in enumerate((24, 25)):
        _car.alpha_composite(cut(CITY, col, row), (i * TILE, j * TILE))
_car = _car.crop(_car.getbbox())
truck.alpha_composite(_car, ((48 - _car.width) // 2, 32 - _car.height - 1))

smelter = Image.new("RGBA", (TILE, 32), (0, 0, 0, 0))    # furnace + chimney fire
smelter.alpha_composite(cut(ENV, 54, 7), (0, 0))         # lit furnace face (tall)
smelter.alpha_composite(cut(INDOOR, 14, 14), (0, 16))
chem = cut(INDOOR, 6, 12)                                # counter with teal flasks
parts = cut(INDOOR, 15, 14)
munitions = over(cut(INDOOR, 15, 14), cut(ENV, 16, 5))
assembly = Image.new("RGBA", (TILE, 32), (0, 0, 0, 0))
assembly.alpha_composite(cut(ENV, 15, 0), (0, 2))        # anvil over a workbench
assembly.alpha_composite(cut(INDOOR, 0, 12), (0, 16))
bridge_fx = cut(ENV, 45, 18)                             # trestle segment
toolkit = cut(ENV, 44, 16)

TILES_16 = [dirt, dirt_b, road, road_b, rock, grass, trees, water, span,
            roof_a, roof_b, roof_c, vein, seam, pit, depot, chem, parts,
            munitions, bridge_fx, toolkit]
LABELS = ["dirt", "dirt_b", "road", "road_b", "rock", "grass", "trees", "water",
          "span", "roof_a", "roof_b", "roof_c", "vein", "seam", "pit", "depot",
          "chem", "parts", "munitions", "bridge", "toolkit",
          "smelter", "assembly", "truck"]


def build() -> None:
    sheets = PACK / "sheets"
    sheets.mkdir(exist_ok=True)
    atlas = Image.new("RGBA", (max(len(TILES_16) * TILE, 48 * 2 + 32), 80), (0, 0, 0, 0))
    for i, img in enumerate(TILES_16):
        atlas.alpha_composite(img, (i * TILE, 0))
    atlas.alpha_composite(smelter, (0, 16))       # tall sprites on the y=16 band
    atlas.alpha_composite(assembly, (16, 16))
    atlas.alpha_composite(truck, (0, 48))         # truck on the y=48 band
    atlas.save(sheets / "tiles.png")
    for src in (PACK / "src").glob("*.png"):
        shutil.copy(src, sheets / src.name.lower().replace("-", "_"))

    imgs = TILES_16 + [smelter, assembly, truck]
    scale, pad, label_h = 5, 8, 14
    cell_w = TILE * 3 * scale + pad
    cell_h = 32 * scale + label_h + pad
    cols = 8
    rows = (len(imgs) + cols - 1) // cols
    proof = Image.new("RGBA", (cols * cell_w + pad, rows * cell_h + pad), (28, 30, 40, 255))
    draw = ImageDraw.Draw(proof)
    for i, (img, label) in enumerate(zip(imgs, LABELS)):
        cx = pad + (i % cols) * cell_w
        cy = pad + (i // cols) * cell_h
        proof.alpha_composite(
            img.resize((img.width * scale, img.height * scale), Image.NEAREST), (cx, cy))
        draw.text((cx, cy + 32 * scale + 2), label, fill=(220, 226, 240, 255))
    proof.save(PACK / "proof.png")
    print(f"tiles   {atlas.size[0]}x{atlas.size[1]} -> {sheets / 'tiles.png'}")
    print(f"chars   {len(list((PACK / 'src').glob('*.png')))} sheets copied")
    print(f"proof   -> {PACK / 'proof.png'}")


if __name__ == "__main__":
    build()
