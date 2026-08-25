"""Regenerate the documentation media set from the recorded demo traces.

    python examples/record_demos.py        # first: fresh traces
    python examples/capture_media.py       # then: docs/media/*.png + *.gif

Uses headless Chromium (playwright) to drive the real viewer, so screenshots
are exactly what a spectator sees.
"""
from __future__ import annotations

from pathlib import Path
import io
import sys

from PIL import Image
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
MEDIA = ROOT / "docs" / "media"
VIEW = {"width": 1280, "height": 800}

# (scenario, output name, sim-ms, extra JS to run before the shot)
SHOTS = [
    ("bridge_repair", "bridge_repair", 12_000, "select('engineer-1')"),
    ("bridge_repair", "bridge_repair_done", 22_700, ""),
    ("train_evacuation", "train_evacuation", 21_000, ""),
    ("train_evacuation", "train_evacuation_follow", 30_000,
     "setFollow('p04'); select('p04')"),
    ("pokemon_lite", "pokemon_overworld", 6_000, ""),
    ("pokemon_lite", "pokemon_battle", 16_000, "select('ash')"),
    ("factorio_lite", "factorio", 45_000, "select('furnace-1')"),
    ("overcooked_lite", "overcooked", 40_000, ""),
    ("saboteur_bridge", "saboteur", 10_500, "select('worker-3')"),
    ("city_evacuation", "city_evacuation", 45_000, ""),
    ("city_evacuation", "city_evacuation_heave", 114_500, ""),
    ("forge", "forge", 220_000, ""),
    ("forge", "forge_frontier", 300_000, "select('guard-01')"),
]

# (scenario, output name, start-ms, end-ms, frames, frame duration ms)
GIFS = [
    ("train_evacuation", "train_evacuation", 0, 72_800, 90, 90),
    ("pokemon_lite", "pokemon_lite", 0, 25_700, 70, 100),
    ("overcooked_lite", "overcooked", 0, 72_700, 90, 90),
    ("city_evacuation", "city_evacuation", 0, 180_000, 120, 80),
    ("forge", "forge", 0, 300_000, 120, 80),
]


def capture(page, scenario: str) -> None:
    page.goto((ROOT / "runs" / f"{scenario}.html").resolve().as_uri())
    page.wait_for_timeout(1200)
    page.evaluate("setPlaying(false)")


def main() -> None:
    MEDIA.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport=VIEW, device_scale_factor=2)
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))

        for scenario, name, t, extra in SHOTS:
            capture(page, scenario)
            page.evaluate(f"setTime({t}, {{silent: true}})")
            if extra:
                page.evaluate(extra)
            page.wait_for_timeout(450)
            page.screenshot(path=MEDIA / f"{name}.png")
            print(f"shot  {name}.png")

        gif_page = browser.new_page(viewport=VIEW)  # 1x scale keeps GIFs small
        for scenario, name, start, end, count, duration in GIFS:
            capture(gif_page, scenario)
            frames: list[Image.Image] = []
            for index in range(count):
                t = start + (end - start) * index / (count - 1)
                gif_page.evaluate(f"setTime({t:.0f})")  # not silent: tweens + arcs
                gif_page.wait_for_timeout(70)
                png = gif_page.screenshot()
                frame = Image.open(io.BytesIO(png)).convert("RGB")
                frame.thumbnail((820, 820))
                frames.append(frame.quantize(colors=128, dither=Image.Dither.NONE))
            frames[0].save(
                MEDIA / f"{name}.gif", save_all=True, append_images=frames[1:],
                duration=duration, loop=0, optimize=True,
            )
            print(f"gif   {name}.gif ({(MEDIA / f'{name}.gif').stat().st_size // 1024} KB)")

        if errors:
            print("PAGE ERRORS:", errors, file=sys.stderr)
            sys.exit(1)
        browser.close()


if __name__ == "__main__":
    main()
