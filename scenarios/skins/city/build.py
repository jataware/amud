"""Compose the shared city skin pack (train_evacuation + city_evacuation).

Cuts street/rooftop/park/river tiles from the vendored Kenney CC0 sheets
(warren/viz/assets/skin_src/) and pairs them with Shade's CC0 Puny
Characters (vendored under src/). Writes sheets/tiles.png, copies the
character sheets, and drops proof.png for eyeballing.

Usage:  python scenarios/skins/city/build.py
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
CITY = Image.open(KENNEY / "city.png").convert("RGBA")
MAGENTA = (255, 0, 255)


def keyed(img: Image.Image) -> Image.Image:
    px = img.load()
    for y in range(img.height):
        for x in range(img.width):
            r, g, b, a = px[x, y]
            if (r, g, b) == MAGENTA or (r > 240 and b > 240 and g < 40):
                px[x, y] = (0, 0, 0, 0)
    return img


def cut(sheet: Image.Image, col: int, row: int, w: int = 1, h: int = 1) -> Image.Image:
    x, y = col * STEP, row * STEP
    return keyed(sheet.crop((x, y, x + TILE + (w - 1) * STEP, y + TILE + (h - 1) * STEP)))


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


# ----------------------------------------------------------------- terrain
asphalt_a = cut(CITY, 11, 19)
asphalt_b = cut(CITY, 10, 20)
asphalt_c = shaded(cut(CITY, 11, 19), 0.93)

platform = cut(CITY, 3, 19).copy()      # tan pavement + painted platform edge
d = ImageDraw.Draw(platform)
d.rectangle([0, 13, 15, 14], fill=(240, 196, 108, 255))

roof_red = cut(CITY, 1, 1)
roof_gray = cut(CITY, 9, 1)
roof_tan = cut(CITY, 25, 1)

grass = cut(CITY, 0, 24)
tree = over(grass, cut(CITY, 33, 11))

water = cut(ENV, 0, 0)
planks = cut(ENV, 8, 3)

# ----------------------------------------------------------------- sprites
rubble = Image.new("RGBA", (TILE, TILE), (0, 0, 0, 0))
rubble.alpha_composite(cut(ENV, 54, 19))          # mound
rubble.alpha_composite(cut(ENV, 54, 21))          # rocks over it

# the orange sedan (side view) is split across 3x2 tiles: stitch them
# edge-to-edge (the sheet's 1px gutters run through multi-tile art)
_car = Image.new("RGBA", (48, 32), (0, 0, 0, 0))
for i, col in enumerate((31, 32, 33)):
    for j, row in enumerate((24, 25)):
        _car.alpha_composite(cut(CITY, col, row), (i * TILE, j * TILE))
_car = _car.crop(_car.getbbox())
train = Image.new("RGBA", (48, 32), (0, 0, 0, 0))
train.alpha_composite(_car, ((48 - _car.width) // 2, 32 - _car.height - 1))

TILES_16 = [asphalt_a, asphalt_b, asphalt_c, platform, roof_red, roof_gray,
            roof_tan, grass, tree, water, planks, rubble]
LABELS = ["asphalt_a", "asphalt_b", "asphalt_c", "platform", "roof_red",
          "roof_gray", "roof_tan", "grass", "tree", "water", "planks",
          "rubble", "train"]


def build() -> None:
    sheets = PACK / "sheets"
    sheets.mkdir(exist_ok=True)
    atlas = Image.new("RGBA", (len(TILES_16) * TILE, 48), (0, 0, 0, 0))
    for i, img in enumerate(TILES_16):
        atlas.alpha_composite(img, (i * TILE, 0))
    atlas.alpha_composite(train, (0, 16))         # 48x32 sprite below row 0
    atlas.save(sheets / "tiles.png")
    for src in (PACK / "src").glob("*.png"):
        shutil.copy(src, sheets / src.name.lower().replace("-", "_"))

    imgs = TILES_16 + [train]
    scale, pad, label_h = 5, 8, 14
    cell_w = TILE * 2 * scale + pad
    cell_h = TILE * scale + label_h + pad
    proof = Image.new("RGBA", (len(imgs) * cell_w + pad, cell_h + pad), (28, 30, 40, 255))
    draw = ImageDraw.Draw(proof)
    for i, (img, label) in enumerate(zip(imgs, LABELS)):
        cx, cy = pad + i * cell_w, pad
        for qy in range(0, img.height * scale, 8):
            for qx in range(0, img.width * scale, 8):
                if (qx // 8 + qy // 8) % 2 == 0:
                    draw.rectangle([cx + qx, cy + qy, cx + qx + 7, cy + qy + 7],
                                   fill=(40, 44, 56, 255))
        proof.alpha_composite(
            img.resize((img.width * scale, img.height * scale), Image.NEAREST), (cx, cy))
        draw.text((cx, cy + TILE * scale + 2), label, fill=(220, 226, 240, 255))
    proof.save(PACK / "proof.png")
    print(f"tiles   {atlas.size[0]}x{atlas.size[1]} -> {sheets / 'tiles.png'}")
    print(f"chars   {len(list((PACK / 'src').glob('*.png')))} sheets copied")
    print(f"proof   -> {PACK / 'proof.png'}")


if __name__ == "__main__":
    build()
