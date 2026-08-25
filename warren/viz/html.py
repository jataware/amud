"""Build viewer HTML: single-file exports and live spectator pages.

``export_html(trace)`` produces one double-clickable file with PixiJS, the
viewer, and the trace all inlined — the shareable artifact. ``live_html``
produces the same viewer pointed at a WebSocket for the hosted demo.
"""
from __future__ import annotations

from pathlib import Path
import base64
import html as _html
import json

from .skin import load_pack, pack_js, resolve_pack

ASSETS = Path(__file__).parent / "assets"


def _skin_js() -> str:
    """Inline the pixel-art atlas (built by examples/build_skin.py), if present."""
    png, meta = ASSETS / "skin.png", ASSETS / "skin.json"
    if not (png.exists() and meta.exists()):
        return ""
    skin = json.loads(meta.read_text())
    skin["url"] = "data:image/png;base64," + base64.b64encode(png.read_bytes()).decode()
    return f"window.WARREN_SKIN = {json.dumps(skin, separators=(',', ':'))};"

_PAGE = """<!doctype html>
<html>
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<style>{css}</style>
</head>
<body>
<div id="stage"></div>
<div id="vignette"></div>
<div id="hud" class="panel">
  <div class="title" id="title">warren</div>
  <div class="desc" id="desc"></div>
  <div id="goals"></div>
  <div id="popstats"></div>
</div>
<div id="eventspanel" class="panel">
  <h3>events <span class="r dim" id="evcount"></span></h3>
  <div id="eventlist"></div>
</div>
<div id="roster" class="panel"><h3>agents</h3><div id="agents"></div></div>
<div id="inspector" class="panel"></div>
<div id="toasts"></div>
<div id="activity" class="panel">
  <div id="activityhead">
    <button id="play" class="on">⏸</button>
    <span id="clock">t=0.0s</span>
    <select id="speed">
      <option value="2">2×</option>
      <option value="8" selected>8×</option>
      <option value="32">32×</option>
      <option value="128">128×</option>
    </select>
    <span id="livebadge">● LIVE</span>
    <span class="acthint" id="actlegend"></span>
    <button id="collapse" class="mini" title="collapse lanes">⌄</button>
  </div>
  <div id="lanewrap"><canvas id="lanes"></canvas></div>
  <div id="axisrow">
    <canvas id="density"></canvas>
    <input type="range" id="scrub" min="0" max="1" value="0" step="100">
  </div>
</div>
<script>{pixi}</script>
<script>{bootstrap}</script>
<script>{viewer}</script>
</body>
</html>
"""


def _page(title: str, bootstrap: str) -> str:
    return _PAGE.format(
        title=_html.escape(title),
        css=(ASSETS / "viewer.css").read_text(),
        pixi=(ASSETS / "pixi.min.js").read_text(),
        bootstrap=_skin_js() + "\n" + bootstrap,
        viewer=(ASSETS / "viewer.js").read_text(),
    )


def _pack_js_for(ref: str | Path | None) -> str:
    """Resolve a skin-pack ref (from a header or caller) and inline it.
    Unresolvable refs degrade to no pack — the viewer falls back to the
    global skin/emoji theme rather than failing the export."""
    if not ref:
        return ""
    pack_dir = resolve_pack(ref)
    return pack_js(load_pack(pack_dir)) if pack_dir else ""


def export_html(records: list[dict], out: str | Path, *, title: str | None = None,
                skin: str | Path | None = None) -> Path:
    """One self-contained HTML file embedding the whole trace. ``skin``
    overrides the scenario's declared skin pack (header meta)."""
    header = next((r for r in records if r.get("kind") == "header"), {})
    title = title or f"warren · {header.get('scenario', 'trace')}"
    blob = json.dumps(records, separators=(",", ":")).replace("</", "<\\/")
    pack = _pack_js_for(skin or header.get("meta", {}).get("skin"))
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(_page(title, pack + f"window.WARREN_TRACE = {blob};"))
    return out


def live_html(ws_url: str, out: str | Path | None = None, *, title: str = "warren · live",
              skin: str | Path | None = None) -> str:
    page = _page(title, _pack_js_for(skin) + f"window.WARREN_WS = {json.dumps(ws_url)};")
    if out is not None:
        out = Path(out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(page)
    return page
