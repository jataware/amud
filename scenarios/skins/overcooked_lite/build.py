"""Compose the overcooked_lite skin pack sheets.

Cuts kitchen tiles from the vendored Kenney CC0 roguelike sheets
(warren/viz/assets/skin_src/) and pairs them with Shade's CC0 Puny
Characters worker sprites (vendored under src/). Writes:

  sheets/tiles.png       kitchen terrain + station sprites
  sheets/chef_red.png    cook-a, 8-direction animated worker (as shipped)
  sheets/chef_cyan.png   cook-b
  proof.png              labeled contact sheet for eyeballing

Usage:  python scenarios/skins/overcooked_lite/build.py
"""
from __future__ import annotations

from pathlib import Path
import shutil

from PIL import Image, ImageDraw

PACK = Path(__file__).resolve().parent
ROOT = PACK.parents[2]
KENNEY = ROOT / "warren" / "viz" / "assets" / "skin_src"

STEP = 17  # kenney sheets: 16px tile + 1px gutter
TILE = 16

ENV = Image.open(KENNEY / "env.png").convert("RGBA")
INDOOR = Image.open(KENNEY / "indoor.png").convert("RGBA")


def cut(sheet: Image.Image, col: int, row: int) -> Image.Image:
    x, y = col * STEP, row * STEP
    return sheet.crop((x, y, x + TILE, y + TILE))


def tall(*layers: tuple[Image.Image, int] | tuple[Image.Image, int, int]) -> Image.Image:
    """Stack tiles into one 16x32 sprite: [(img, y_offset[, x_offset]), ...]."""
    out = Image.new("RGBA", (TILE, 32), (0, 0, 0, 0))
    for img, y, *x in layers:
        out.alpha_composite(img, (x[0] if x else 0, y))
    return out


def shaded(img: Image.Image, factor: float) -> Image.Image:
    out = img.copy()
    px = out.load()
    for y in range(out.height):
        for x in range(out.width):
            r, g, b, a = px[x, y]
            px[x, y] = (int(r * factor), int(g * factor), int(b * factor), a)
    return out


floor = cut(ENV, 8, 2)             # warm wood planks
floor_dark = shaded(cut(ENV, 9, 2), 0.94)  # plank partner, slightly deeper
counter_a = cut(INDOOR, 0, 12)     # steel-top counters (the kitchen "walls")
counter_b = cut(INDOOR, 1, 12)
counter_c = cut(INDOOR, 2, 12)
board = cut(INDOOR, 5, 12)         # prep counter with ingredient jars
oven = cut(INDOOR, 14, 14)
cauldron = cut(ENV, 13, 0)         # pot over open flame
produce = cut(ENV, 12, 2)
awning = cut(ENV, 11, 0)           # green-striped market awning

crate = counter_b.copy()           # onion crate: produce heaped on a counter
crate.alpha_composite(produce.crop((2, 4, 14, 12)), (2, 0))

# 16px tiles on row 0; 16x32 station sprites on the y=32 band
TILES_16 = [floor, floor_dark, counter_a, counter_b, counter_c, board, crate]
STOVE = tall((oven, 16), (cauldron, 4))
WINDOW = tall((awning, 7), (counter_a, 16))
TILES_32 = [STOVE, WINDOW]


def build() -> None:
    sheets = PACK / "sheets"
    sheets.mkdir(exist_ok=True)
    atlas = Image.new("RGBA", (max(len(TILES_16), len(TILES_32)) * TILE, 64), (0, 0, 0, 0))
    for i, img in enumerate(TILES_16):
        atlas.alpha_composite(img, (i * TILE, 0))
    for i, img in enumerate(TILES_32):
        atlas.alpha_composite(img, (i * TILE, 32))
    atlas.save(sheets / "tiles.png")
    shutil.copy(PACK / "src" / "Human-Worker-Red.png", sheets / "chef_red.png")
    shutil.copy(PACK / "src" / "Human-Worker-Cyan.png", sheets / "chef_cyan.png")

    # proof sheet: 5x, labeled
    labels = ["floor", "floor_dk", "cntr_a", "cntr_b", "cntr_c", "board", "crate",
              "stove", "window"]
    imgs = TILES_16 + TILES_32
    scale, pad, label_h = 5, 8, 14
    cell_w = TILE * scale + pad
    cell_h = 32 * scale + label_h + pad
    proof = Image.new("RGBA", (len(imgs) * cell_w + pad, cell_h + pad), (28, 30, 40, 255))
    draw = ImageDraw.Draw(proof)
    for i, (img, label) in enumerate(zip(imgs, labels)):
        cx, cy = pad + i * cell_w, pad + (32 - img.height) * scale
        for qy in range(0, img.height * scale, 8):
            for qx in range(0, TILE * scale, 8):
                if (qx // 8 + qy // 8) % 2 == 0:
                    draw.rectangle([cx + qx, cy + qy, cx + qx + 7, cy + qy + 7],
                                   fill=(40, 44, 56, 255))
        proof.alpha_composite(
            img.resize((img.width * scale, img.height * scale), Image.NEAREST), (cx, cy))
        draw.text((cx, pad + 32 * scale + 2), label, fill=(220, 226, 240, 255))
    proof.save(PACK / "proof.png")
    print(f"tiles   {atlas.size[0]}x{atlas.size[1]} -> {sheets / 'tiles.png'}")
    print(f"proof   -> {PACK / 'proof.png'}")


if __name__ == "__main__":
    build()
