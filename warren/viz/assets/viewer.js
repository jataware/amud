/* WARREN viewer: top-down PixiJS replay/live spectator.
 *
 * Consumes a warren-trace/1 record stream from one of:
 *   - window.WARREN_TRACE      (array of records, embedded single-file export)
 *   - window.WARREN_TRACE_URL  (fetch a .jsonl)
 *   - window.WARREN_WS         (live WebSocket; same records)
 *
 * God mode: drag to pan, wheel to zoom. Click an agent (map or roster) to
 * inspect; follow locks the camera and applies that agent's fog-of-war.
 */
"use strict";

const CELL = 44;
const ROOM_UNIT = CELL * 2.6;
const ROOM_W = CELL * 2.3, ROOM_H = CELL * 1.7;
const SPACE_GAP = CELL * 3.2;
const TWEEN_MS = 260;
const CHECKPOINT_EVERY = 400;

// ------------------------------------------------------------------- state
const trace = {
  header: null, genesis: null,
  events: [],
  wakes: new Map(),   // agent -> [wake records]
  goals: [],          // goals records, chronological
  end: null,
  maxT: 0,
};
let world = null, appliedCount = 0, checkpoints = [];
let simT = 0, playing = true, speed = 8, live = false, liveEdge = true;
let selected = null, following = null;

let app, camera, layers = {}, sprites = new Map();
const textureCache = new Map();
const layout = new Map();          // place id -> {x, y, space, tile, terrain}
const spaceBoxes = [];
let ambient = [];                  // decorations: {spr, base, phase, kind}
let floaters = [];                 // rising text/sprite effects
let bursts = [];                   // particle bursts
let flights = [];                  // message envelopes in flight
let shakeAmp = 0;
let goalsSeen = 0;                 // goals records consumed for toasts
let goalStatuses = {};             // last known status per goal id

// -------------------------------------------------------------- trace load
function ingest(record) {
  if (record.kind === "header") { trace.header = record; onHeader(); }
  else if (record.kind === "genesis") { trace.genesis = record.world; }
  else if (record.kind === "event") {
    trace.events.push(record);
    trace.maxT = Math.max(trace.maxT, record.t);
    if (live && document.getElementById("eventlist").dataset.built) appendEventRow(record, trace.events.length - 1);
  } else if (record.kind === "wake") {
    if (!trace.wakes.has(record.agent)) trace.wakes.set(record.agent, []);
    trace.wakes.get(record.agent).push(record);
    trace.maxT = Math.max(trace.maxT, record.t);
  } else if (record.kind === "goals") {
    trace.goals.push(record);
  } else if (record.kind === "end") {
    trace.end = record; trace.maxT = Math.max(trace.maxT, record.t);
  }
}

async function loadTrace() {
  if (window.WARREN_TRACE) {
    window.WARREN_TRACE.forEach(ingest);
    afterLoad();
  } else if (window.WARREN_TRACE_URL) {
    const res = await fetch(window.WARREN_TRACE_URL);
    (await res.text()).split("\n").filter(Boolean).forEach(l => ingest(JSON.parse(l)));
    afterLoad();
  } else if (window.WARREN_WS) {
    live = true;
    document.getElementById("livebadge").classList.add("on");
    const url = window.WARREN_WS.startsWith("ws") ? window.WARREN_WS :
      (location.protocol === "https:" ? "wss://" : "ws://") + location.host + window.WARREN_WS;
    const ws = new WebSocket(url);
    let started = false;
    let lastRebuild = 0, rebuildTimer = null;
    const rebuildIndexes = () => {
      lastRebuild = performance.now();
      // the derived replay structures (status index, lanes, tracks, legend,
      // despawns) must follow the stream, not freeze at genesis
      buildTracks();
      buildLanes();
      refreshScrubMax();
      drawDensity();
      if (liveEdge) setTime(trace.maxT);
      syncPanels(true);
    };
    const markEnded = () => {
      const b = document.getElementById("livebadge");
      b.textContent = "\u25cb ENDED";
      b.classList.remove("on");
    };
    ws.onmessage = (msg) => {
      const record = JSON.parse(msg.data);
      if (record.kind === "heartbeat") return;
      ingest(record);
      if (!started && trace.header && trace.genesis) { started = true; afterLoad(); }
      if (!started) return;
      if (record.kind === "end") {   // terminal frame: final state, then done
        rebuildIndexes();
        markEnded();
        ws.close();
        return;
      }
      // bounded coalesced rebuild (at most ~2/s), never O(history) per record
      if (performance.now() - lastRebuild > 500) rebuildIndexes();
      else if (!rebuildTimer)
        rebuildTimer = setTimeout(() => { rebuildTimer = null; rebuildIndexes(); }, 520);
    };
    ws.onclose = () => markEnded();
  }
}

function installRosterClicks() {
  document.getElementById("agents").addEventListener("click", e => {
    const row = e.target.closest(".agent-row");
    if (!row) return;
    const id = row.dataset.agent;
    select(id);
    setFollow(id);
  });
}

function afterLoad() {
  installRosterClicks();
  buildScene();
  buildEventList();
  buildLanes();
  drawDensity();
  refreshScrubMax();
  setTime(live ? trace.maxT : 0, { silent: true });
  requestAnimationFrame(tick);
}

// -------------------------------------------------------------- world fold
function freshWorld() {
  const w = { ents: new Map(), rels: new Map(), containerOf: new Map(), occupants: new Map() };
  for (const e of trace.genesis.entities) w.ents.set(e.id, JSON.parse(JSON.stringify(e)));
  for (const r of trace.genesis.relations) addRel(w, JSON.parse(JSON.stringify(r)));
  return w;
}
const relKey = (s, k, d) => s + "\u0000" + k + "\u0000" + d;
function addRel(w, rel) {
  w.rels.set(relKey(rel.src, rel.kind, rel.dst), rel);
  if (rel.kind === "at") setContainer(w, rel.src, rel.dst);
  if (rel.kind === "holds") setContainer(w, rel.dst, rel.src);
}
function delRel(w, src, kind, dst) {
  w.rels.delete(relKey(src, kind, dst));
  if (kind === "at") clearContainer(w, src, dst);
  if (kind === "holds") clearContainer(w, dst, src);
}
function setContainer(w, id, container) {
  const prev = w.containerOf.get(id);
  if (prev && w.occupants.has(prev)) w.occupants.get(prev).delete(id);
  w.containerOf.set(id, container);
  if (!w.occupants.has(container)) w.occupants.set(container, new Set());
  w.occupants.get(container).add(id);
}
function clearContainer(w, id, container) {
  if (w.containerOf.get(id) === container) w.containerOf.delete(id);
  if (w.occupants.has(container)) w.occupants.get(container).delete(id);
}
function applyEvent(w, ev) {
  const d = ev.delta || {};
  for (const e of d.spawn || []) w.ents.set(e.id, JSON.parse(JSON.stringify(e)));
  for (const [id, fld, val] of d.set || []) { const e = w.ents.get(id); if (e) e.state[fld] = val; }
  for (const [id, fld, amt] of d.inc || []) { const e = w.ents.get(id); if (e) e.state[fld] = (e.state[fld] || 0) + amt; }
  for (const [s, k, dd, fld, val] of d.rset || []) { const r = w.rels.get(relKey(s, k, dd)); if (r) r.state[fld] = val; }
  for (const [s, k, dd] of d["rel-"] || []) delRel(w, s, k, dd);
  for (const r of d["rel+"] || []) addRel(w, JSON.parse(JSON.stringify(r)));
  for (const id of d.despawn || []) {
    const c = w.containerOf.get(id);
    if (c && w.occupants.has(c)) w.occupants.get(c).delete(id);
    w.containerOf.delete(id); w.occupants.delete(id); w.ents.delete(id);
  }
}
function snapshot(w) { return JSON.stringify({ ents: [...w.ents.values()], rels: [...w.rels.values()] }); }
function restore(json) {
  const data = JSON.parse(json);
  const w = { ents: new Map(), rels: new Map(), containerOf: new Map(), occupants: new Map() };
  for (const e of data.ents) w.ents.set(e.id, e);
  for (const r of data.rels) addRel(w, r);
  return w;
}
function placeOf(w, id) {
  let cur = id, hops = 0;
  while (cur != null && hops++ < 16) {
    const e = w.ents.get(cur);
    if (!e) return null;
    if (e.kind === "place") return cur;
    cur = w.containerOf.get(cur);
  }
  return null;
}
function upperBound(events, t) {
  let lo = 0, hi = events.length;
  while (lo < hi) { const mid = (lo + hi) >> 1; if (events[mid].t <= t) lo = mid + 1; else hi = mid; }
  return lo;
}

function setTime(t, opts = {}) {
  t = Math.max(0, Math.min(t, trace.maxT));
  const bigJump = Math.abs(t - simT) > 5000;
  const target = upperBound(trace.events, t);
  if (!world || target < appliedCount) {
    let cp = null;
    for (const c of checkpoints) if (c.index <= target) cp = c; else break;
    world = cp ? restore(cp.snapshot) : freshWorld();
    appliedCount = cp ? cp.index : 0;
  }
  while (appliedCount < target) {
    const ev = trace.events[appliedCount++];
    applyEvent(world, ev);
    if (!bigJump && !opts.silent) spawnEffect(ev);
    if (appliedCount % CHECKPOINT_EVERY === 0 &&
        (checkpoints.length === 0 || checkpoints[checkpoints.length - 1].index < appliedCount)) {
      checkpoints.push({ index: appliedCount, snapshot: snapshot(world) });
    }
  }
  simT = t;
  consumeGoalRecords(bigJump || opts.silent);
  syncScene(!bigJump);
  syncPanels(opts.silent || bigJump);
}

function consumeGoalRecords(silent) {
  // toast newly-completed/failed goals as the playhead passes them
  let idx = 0;
  while (idx < trace.goals.length && trace.goals[idx].t <= simT) idx++;
  if (idx < goalsSeen) {  // scrubbed backwards: resync quietly
    goalStatuses = {};
    for (let i = 0; i < idx; i++)
      for (const g of trace.goals[i].goals) goalStatuses[g.id] = g.status;
    goalsSeen = idx;
    return;
  }
  for (let i = goalsSeen; i < idx; i++) {
    for (const g of trace.goals[i].goals) {
      const prev = goalStatuses[g.id];
      if (!silent && prev && prev !== g.status && g.status !== "pending") {
        toast(`${g.status === "completed" ? "✓" : "✗"} ${g.description || g.id}`,
              g.status === "failed");
      }
      goalStatuses[g.id] = g.status;
    }
  }
  goalsSeen = idx;
}

// ------------------------------------------------------------------ layout
function computeLayout() {
  const spaces = new Map();  // insertion order = scenario authoring order
  for (const e of trace.genesis.entities) {
    if (e.kind !== "place" || !e.components.pos) continue;
    const pos = e.components.pos;
    if (!spaces.has(pos.space)) spaces.set(pos.space, []);
    spaces.get(pos.space).push({ id: e.id, ...pos });
  }
  const metrics = new Map();
  for (const [name, cells] of spaces.entries()) {
    const tile = cells.every(c => c.tile);
    const unit = tile ? CELL : ROOM_UNIT;
    const minX = Math.min(...cells.map(c => c.x)), minY = Math.min(...cells.map(c => c.y));
    const maxX = Math.max(...cells.map(c => c.x)), maxY = Math.max(...cells.map(c => c.y));
    metrics.set(name, { tile, unit, minX, minY,
                        w: (maxX - minX + 1) * unit, h: (maxY - minY + 1) * unit });
  }
  // origin per space: scenario-authored grid hint if present, else one row
  const hint = (trace.header.meta || {}).space_layout || null;
  const origins = new Map();
  if (hint) {
    const colW = [], rowH = [];
    for (const name of spaces.keys()) {
      const [col, row] = hint[name] || [0, 0];
      const m = metrics.get(name);
      colW[col] = Math.max(colW[col] || 0, m.w);
      rowH[row] = Math.max(rowH[row] || 0, m.h);
    }
    const colX = [], rowY = [];
    let acc = 0;
    for (let i = 0; i < colW.length; i++) { colX[i] = acc; acc += (colW[i] || 0) + SPACE_GAP; }
    acc = 0;
    for (let i = 0; i < rowH.length; i++) { rowY[i] = acc; acc += (rowH[i] || 0) + SPACE_GAP; }
    for (const name of spaces.keys()) {
      const [col, row] = hint[name] || [0, 0];
      origins.set(name, { x: colX[col], y: rowY[row] });
    }
  } else {
    let offsetX = 0;
    for (const name of spaces.keys()) {
      origins.set(name, { x: offsetX, y: 0 });
      offsetX += metrics.get(name).w + SPACE_GAP;
    }
  }
  for (const [name, cells] of spaces.entries()) {
    const m = metrics.get(name);
    const o = origins.get(name);
    for (const c of cells) {
      layout.set(c.id, {
        x: o.x + (c.x - m.minX) * m.unit + m.unit / 2,
        y: o.y + (c.y - m.minY) * m.unit + m.unit / 2,
        space: name, tile: c.tile, terrain: c.terrain, gx: c.x, gy: c.y,
      });
    }
    spaceBoxes.push({ name, x: o.x, y: o.y, w: m.w, h: m.h, tile: m.tile });
  }
}

// ------------------------------------------------------------------- theme
function glyphFor(ent) {
  const th = trace.header.theme || {};
  return th["id:" + ent.id] || th["template:" + ent.template] || th["kind:" + ent.kind] || {};
}
function terrainGlyph(terrain) { return (trace.header.theme || {})["terrain:" + terrain] || {}; }
function colorOf(hex, fallback) { return (hex && /^#/.test(hex)) ? parseInt(hex.slice(1), 16) : fallback; }
function hash32(s) {
  let h = 2166136261;
  for (let i = 0; i < s.length; i++) { h ^= s.charCodeAt(i); h = Math.imul(h, 16777619); }
  return h >>> 0;
}
function hashColor(s) { return hslToHex(hash32(s) % 360, 28, 22); }
function hslToHex(h, s, l) {
  s /= 100; l /= 100;
  const k = n => (n + h / 30) % 12;
  const a = s * Math.min(l, 1 - l);
  const f = n => l - a * Math.max(-1, Math.min(k(n) - 3, Math.min(9 - k(n), 1)));
  return (Math.round(f(0) * 255) << 16) | (Math.round(f(8) * 255) << 8) | Math.round(f(4) * 255);
}
function shade(color, factor) {  // factor 1.0 = unchanged
  const r = Math.min(255, ((color >> 16) & 255) * factor);
  const g = Math.min(255, ((color >> 8) & 255) * factor);
  const b = Math.min(255, (color & 255) * factor);
  return (Math.round(r) << 16) | (Math.round(g) << 8) | Math.round(b);
}
// pixel-art skin: 16px Kenney tiles from window.WARREN_SKIN (optional).
// Any key missing from the atlas silently falls back to the emoji theme.
const SKIN = window.WARREN_SKIN || null;
let skinBase = null;
const skinTexCache = new Map();
function skinTexture(key) {
  if (!SKIN || !SKIN.map[key]) return null;
  if (!skinBase) {
    skinBase = PIXI.BaseTexture.from(SKIN.url);
    skinBase.scaleMode = PIXI.SCALE_MODES.NEAREST;
  }
  if (!skinTexCache.has(key)) {
    const [x, y, w, h] = SKIN.map[key];
    skinTexCache.set(key, new PIXI.Texture(skinBase, new PIXI.Rectangle(x, y, w, h)));
  }
  return skinTexCache.get(key);
}
function skinFor(ent) {
  const specific = skinTexture("id:" + ent.id) || skinTexture("template:" + ent.template);
  if (specific) return specific;
  // a specific emoji glyph beats the generic kind: pixel fallback (a rattata
  // themed 🐭 must not render as a generic villager)
  const th = trace.header.theme || {};
  if ((th["id:" + ent.id] || th["template:" + ent.template] || {}).sprite) return null;
  return skinTexture("kind:" + ent.kind);
}

// scenario skin pack: per-scenario animated art from window.WARREN_SKIN_PACK
// (see warren/viz/skin.py). Beats the global skin; misses fall through to it.
const PACK = window.WARREN_SKIN_PACK || null;
const packBases = new Map();
const packTexCache = new Map();
function packSheet(name) {
  if (!packBases.has(name)) {
    const base = PIXI.BaseTexture.from(PACK.sheets[name]);
    base.scaleMode = PIXI.SCALE_MODES.NEAREST;
    packBases.set(name, base);
  }
  return packBases.get(name);
}
function packTex(sheet, x, y, w, h) {
  const key = sheet + ":" + x + "," + y + "," + w + "," + h;
  if (!packTexCache.has(key))
    packTexCache.set(key, new PIXI.Texture(packSheet(sheet), new PIXI.Rectangle(x, y, w, h)));
  return packTexCache.get(key);
}
function packEntitySpec(ent) {
  if (!PACK) return null;
  const es = PACK.entities;
  const spec = es["id:" + ent.id] || es["template:" + ent.template];
  if (spec) return spec;
  const th = trace.header.theme || {};
  if ((th["id:" + ent.id] || th["template:" + ent.template] || {}).sprite) return null;
  return es["kind:" + ent.kind] || null;
}
function packTerrain(name) { return (PACK && PACK.terrain[name]) || null; }
function packAnim(spec, state, dir) {
  const a = spec.anims;
  return a[state + "_" + dir] || a[state + "_s"] || a["idle_" + dir] || a["idle_s"] ||
         a[Object.keys(a)[0]];
}
function advancePackAnims(now) {
  if (!PACK) return;
  for (const [, c] of sprites) {
    if (!c._pack || !c.visible) continue;
    const spec = c._pack;
    const a = packAnim(spec, c._walking ? "walk" : "idle", c._dir || "s");
    const [fx, fy] = a.frames[Math.floor((now / 1000) * a.fps + (c._phase || 0)) % a.frames.length];
    const key = fx + "," + fy;
    if (c._frameKey !== key) {
      c._frameKey = key;
      c._spr.texture = packTex(c._sheet, fx, fy, spec.w, spec.h);
    }
  }
}

function emojiTexture(emoji, px) {
  const key = emoji + "@" + px;
  if (!textureCache.has(key)) {
    const text = new PIXI.Text(emoji, { fontSize: px });
    textureCache.set(key, app.renderer.generateTexture(text, { resolution: 2 }));
    text.destroy();
  }
  return textureCache.get(key);
}

// ------------------------------------------------------------------- scene
function onHeader() {
  document.getElementById("title").textContent = trace.header.scenario;
  document.getElementById("desc").textContent = trace.header.desc || "";
}

function buildScene() {
  app = new PIXI.Application({
    resizeTo: window, antialias: true,
    background: PACK && PACK.background ? colorOf(PACK.background, 0x070a12) : 0x070a12,
    autoDensity: true, resolution: window.devicePixelRatio || 1,
  });
  document.getElementById("stage").appendChild(app.view);
  camera = new PIXI.Container();
  app.stage.addChild(camera);
  for (const name of ["ground", "deco", "edges", "places", "shadows", "entities", "labels", "fx"])
    camera.addChild(layers[name] = new PIXI.Container());
  layers.entities.sortableChildren = true;  // tall pack sprites overlap by depth
  computeLayout();
  drawGround();
  drawEdges();
  installCamera();
  centerCamera();
  layoutPanels();
  window.addEventListener("resize", () => { layoutPanels(); drawDensity(); });
}

function drawGround() {
  const g = new PIXI.Graphics();
  layers.ground.addChild(g);
  for (const [id, p] of layout) {
    if (p.tile) {
      const pt = packTerrain(p.terrain);
      if (pt) {
        const n = pt.variants.length;
        const idx = pt.pattern === "checker"
          ? (((p.gx + p.gy) % n) + n) % n : hash32(id) % n;
        const t = new PIXI.Sprite(packTex(pt.sheet, pt.variants[idx][0], pt.variants[idx][1],
                                          pt.px, pt.px));
        t.anchor.set(0.5);
        t.position.set(p.x, p.y);
        // slight overlap: fractional camera zoom otherwise opens hairline seams
        t.width = CELL + 0.6; t.height = CELL + 0.6;
        layers.ground.addChild(t);
        if (/water|wave|river|sea/.test(p.terrain || ""))
          ambient.push({ spr: t, base: { x: t.x, y: t.y, rot: 0, alpha: 1, sy: t.scale.y },
                         phase: (hash32(id) % 628) / 100, kind: "shimmer" });
        continue;
      }
      const glyph = terrainGlyph(p.terrain);
      const tileTex = skinTexture("terrain:" + p.terrain);
      if (tileTex) {
        const t = new PIXI.Sprite(tileTex);
        t.anchor.set(0.5);
        t.position.set(p.x, p.y);
        t.width = CELL; t.height = CELL;
        // deterministic per-cell tint jitter keeps the tilemap from looking stamped
        t.tint = shade(0xffffff, 0.9 + ((hash32(id) % 100) / 100) * 0.14);
        layers.ground.addChild(t);
        if (/water|wave|river|sea/.test(p.terrain || ""))
          ambient.push({ spr: t, base: { x: t.x, y: t.y, rot: 0, alpha: 1, sy: t.scale.y },
                         phase: (hash32(id) % 628) / 100, kind: "shimmer" });
        continue;
      }
      const base = colorOf(glyph.color, hashColor(p.terrain || "plain"));
      // deterministic per-cell shade so ground doesn't read as flat plastic
      const jitter = 0.92 + ((hash32(id) % 100) / 100) * 0.18;
      g.beginFill(shade(base, jitter), 1)
        .drawRoundedRect(p.x - CELL / 2 + 1, p.y - CELL / 2 + 1, CELL - 2, CELL - 2, 5)
        .endFill();
      if (glyph.sprite) {
        const spr = new PIXI.Sprite(emojiTexture(glyph.sprite, 26));
        spr.anchor.set(0.5, 0.62);
        const jx = ((hash32(id + "x") % 100) / 100 - 0.5) * CELL * 0.24;
        const jy = ((hash32(id + "y") % 100) / 100 - 0.5) * CELL * 0.2;
        spr.position.set(p.x + jx, p.y + jy);
        const scale = 0.82 + ((hash32(id + "s") % 100) / 100) * 0.3;
        spr.scale.set(scale);
        spr.alpha = 0.95;
        layers.deco.addChild(spr);
        const water = /water|wave|river|sea/.test(p.terrain || "");
        ambient.push({ spr, base: { x: spr.x, y: spr.y, rot: 0, alpha: spr.alpha, sy: spr.scale.y },
                       phase: (hash32(id) % 628) / 100, kind: water ? "shimmer" : "sway" });
      }
    } else {
      const shadow = new PIXI.Graphics();
      shadow.beginFill(0x000000, 0.4)
        .drawRoundedRect(p.x - ROOM_W / 2 + 3, p.y - ROOM_H / 2 + 5, ROOM_W, ROOM_H, 13).endFill();
      layers.ground.addChild(shadow);
      const room = new PIXI.Graphics();
      room.beginFill(0x16203a, 1).lineStyle(1.6, 0x3d5480, 1)
        .drawRoundedRect(p.x - ROOM_W / 2, p.y - ROOM_H / 2, ROOM_W, ROOM_H, 12).endFill();
      room.beginFill(0xffffff, 0.03)
        .drawRoundedRect(p.x - ROOM_W / 2, p.y - ROOM_H / 2, ROOM_W, ROOM_H / 2.4, 12).endFill();
      room.eventMode = "static"; room.cursor = "pointer";
      room.on("pointertap", () => select(id));
      layers.places.addChild(room);
      const ent = trace.genesis.entities.find(e => e.id === id);
      const label = new PIXI.Text(ent && ent.name !== id ? ent.name : id,
        { fontSize: 12, fill: 0xaebfe4, fontFamily: "Menlo, monospace", fontWeight: "700" });
      label.anchor.set(0.5, 0); label.position.set(p.x, p.y - ROOM_H / 2 + 6);
      layers.places.addChild(label);
    }
  }
}

function drawEdges() {
  const g = new PIXI.Graphics();
  layers.edges.addChild(g);
  const seen = new Set();
  for (const r of trace.genesis.relations) {
    if (r.kind !== "route") continue;
    const a = layout.get(r.src), b = layout.get(r.dst);
    if (!a || !b) continue;
    if (a.tile && b.tile && a.space === b.space) continue;  // implicit on grids
    const key = [r.src, r.dst].sort().join("|");
    if (seen.has(key)) continue;
    seen.add(key);
    // dashed road between rooms / across space links
    const dx = b.x - a.x, dy = b.y - a.y, len = Math.hypot(dx, dy);
    const ux = dx / len, uy = dy / len;
    for (let d = 14; d < len - 14; d += 16)
      g.beginFill(0x3a4c74, 0.7).drawCircle(a.x + ux * d, a.y + uy * d, 2.4).endFill();
  }
}

// entity sprites ------------------------------------------------------------
function entityVisual(ent) {
  let c = sprites.get(ent.id);
  if (!c) {
    c = new PIXI.Container();
    c.eventMode = "static"; c.cursor = "pointer";
    c.on("pointertap", () => { select(ent.id); });
    const isAgent = ent.kind === "agent";
    const size = ent.kind === "item" ? 17 : (isAgent ? 26 : 28);

    const shadow = new PIXI.Graphics();
    shadow.beginFill(0x000000, 0.35).drawEllipse(0, size * 0.42, size * 0.42, size * 0.16).endFill();
    c.addChild(shadow);

    const glyph = glyphFor(ent);
    const pack = packEntitySpec(ent);
    const skinTex = pack ? null : skinFor(ent);
    let spr;
    if (pack) {
      const a = packAnim(pack, "idle", "s");
      // alternate sheets share one layout; the id picks one — crowd variety
      c._sheet = pack.sheets[hash32(ent.id) % pack.sheets.length];
      spr = new PIXI.Sprite(packTex(c._sheet, a.frames[0][0], a.frames[0][1], pack.w, pack.h));
      spr.anchor.set(pack.anchor[0], pack.anchor[1]);
      // natural size: frame pixels mapped onto the tile grid, times scale
      spr.scale.set(((pack.w / PACK.tile) * CELL * pack.scale) / pack.w);
      c._pack = pack;
      c._dir = "s";
      c._walking = false;
    } else if (skinTex) {
      spr = new PIXI.Sprite(skinTex);
      const frame = SKIN.map["id:" + ent.id] || SKIN.map["template:" + ent.template] ||
        SKIN.map["kind:" + ent.kind];
      spr.scale.set((size * 1.45) / frame[3]);  // scale by tile height; wide sprites stay wide
      spr.anchor.set(0.5, 0.55);
    } else {
      const emoji = glyph.sprite ||
        { agent: "🙂", item: "📦", fixture: "🏗️", vehicle: "🚚", encounter: "⚔️" }[ent.kind] || "❔";
      spr = new PIXI.Sprite(emojiTexture(emoji, size));
      spr.anchor.set(0.5, 0.55);
    }
    c.addChild(spr);
    c._spr = spr;
    c._phase = (hash32(ent.id) % 628) / 100;
    c._agent = isAgent;

    if (isAgent) {
      const raw = ent.name !== ent.id ? ent.name : ent.id;
      const short = raw.length > 14 ? raw.slice(0, 13) + "…" : raw;
      const label = new PIXI.Text(short, {
        fontSize: 10, fill: 0xe6edfb, fontFamily: "Menlo, monospace", fontWeight: "600",
      });
      label.anchor.set(0.5, 0.5);
      const chip = new PIXI.Graphics();
      chip.beginFill(0x0a0f1c, 0.72).lineStyle(1, 0x33436b, 0.9)
        .drawRoundedRect(-label.width / 2 - 5, -7, label.width + 10, 14, 7).endFill();
      const plate = new PIXI.Container();
      plate.addChild(chip, label);
      plate.position.set(0, size * 0.75);
      c.addChild(plate);
      c._label = plate;
    }
    if (isAgent) {
      const zzz = new PIXI.Sprite(emojiTexture("💤", 13));
      zzz.anchor.set(0.5); zzz.position.set(11, -15); zzz.visible = false;
      c.addChild(zzz);
      c._zzz = zzz;
    }
    const badge = new PIXI.Text("", { fontSize: 10, fill: 0xf0c46c, fontFamily: "Menlo, monospace",
      fontWeight: "700", stroke: 0x070a12, strokeThickness: 3 });
    badge.anchor.set(0.5, 1); badge.position.set(0, -size * 0.55);
    c.addChild(badge);
    c._badge = badge;
    // wide vehicle sprites sort slightly behind so same-cell agents (a crowd
    // boarding a train) stay visible in front of them
    c._zBias = ent.kind === "vehicle" ? -10 : 0;
    layers.entities.addChild(c);
    sprites.set(ent.id, c);
  }
  return c;
}

function slotOffset(index, count, tile) {
  if (count <= 1) return [0, 0];
  const spread = tile ? CELL * 0.3 : ROOM_W * 0.28;
  const cols = Math.ceil(Math.sqrt(count));
  const col = index % cols, row = Math.floor(index / cols);
  const cx = (cols - 1) / 2, cy = (Math.ceil(count / cols) - 1) / 2;
  return [(col - cx) * spread, (row - cy) * spread * 0.85];
}

function syncScene(animate) {
  const present = new Set();
  const byPlace = new Map();
  for (const [id, ent] of world.ents) {
    if (ent.kind === "place" || ent.kind === "encounter" || ent.kind === "meta") continue;
    const container = world.containerOf.get(id);
    const containerEnt = container && world.ents.get(container);
    if (containerEnt && containerEnt.kind !== "place") continue;  // held / aboard
    const place = placeOf(world, id);
    if (!place || !layout.get(place)) continue;
    if (!byPlace.has(place)) byPlace.set(place, []);
    byPlace.get(place).push(ent);
  }
  for (const [place, ents] of byPlace) {
    const p = layout.get(place);
    ents.sort((a, b) => (a.kind === b.kind ? (a.id < b.id ? -1 : 1) : (a.kind === "agent" ? 1 : -1)));
    const crowded = ents.filter(e => e.kind === "agent").length > 1;
    ents.forEach((ent, i) => {
      present.add(ent.id);
      const c = entityVisual(ent);
      c._crowded = crowded;
      const [dx, dy] = slotOffset(i, ents.length, p.tile);
      moveSprite(c, p.x + dx, p.y + dy, animate);
      let badge = "";
      if (ent.components && ent.components.boardable) {
        const aboard = world.occupants.get(ent.id);
        const n = aboard ? [...aboard].filter(x => world.ents.get(x)?.kind === "agent").length : 0;
        badge = n ? `×${n}` : "";
      } else if (ent.state && ent.state.battle) badge = "⚔️";
      else if (ent.state && ent.state.fainted) badge = "💫";
      c._badge.text = badge;
      c.visible = true;
    });
  }
  for (const [id, c] of sprites) if (!present.has(id)) c.visible = false;
  applyFog();
  updateLabelVisibility();
}

function moveSprite(c, x, y, animate) {
  if (c._tw) { app.ticker.remove(c._tw); c._tw = null; }
  const first = (c.x === 0 && c.y === 0);
  if (!animate || first || Math.hypot(x - c.x, y - c.y) < 1) {
    c.position.set(x, y); c.zIndex = y + (c._zBias || 0); c._walking = false; return;
  }
  const dx = x - c.x, dy = y - c.y;
  if (c._pack)  // face the walk direction; keep the last facing when idle
    c._dir = Math.abs(dx) >= Math.abs(dy) ? (dx > 0 ? "e" : "w") : (dy > 0 ? "s" : "n");
  const sx = c.x, sy = c.y, t0 = performance.now();
  // walking one tile: bounce emoji sprites (pack sprites have real walk cycles)
  const hop = !c._pack && Math.hypot(dx, dy) < CELL * 1.6;
  c._walking = true;
  const step = () => {
    const k = Math.min(1, (performance.now() - t0) / TWEEN_MS);
    const e = k * (2 - k);
    c.position.set(sx + (x - sx) * e, sy + (y - sy) * e);
    c.zIndex = c.y + (c._zBias || 0);
    if (hop && c._spr) c._spr.y = -Math.sin(k * Math.PI) * 5;
    if (k >= 1) {
      c._walking = false;
      if (hop && c._spr) c._spr.y = 0;
      if (c._tw) { app.ticker.remove(c._tw); c._tw = null; }
    }
  };
  c._tw = step;
  app.ticker.add(step);
}

// ---------------------------------------------------------------- effects
function spritePos(id) {
  const c = sprites.get(id);
  if (c && c.visible) return { x: c.x, y: c.y };
  const place = world && placeOf(world, id);
  const p = place && layout.get(place);
  return p ? { x: p.x, y: p.y } : null;
}

function spawnEffect(ev) {
  const at = spritePos(ev.actor);
  if (ev.action === "__deliver__") {
    const from = spritePos(ev.actor), to = spritePos(ev.args.to);
    if (from && to) {
      const env = new PIXI.Sprite(emojiTexture("✉️", 15));
      env.anchor.set(0.5);
      layers.fx.addChild(env);
      flights.push({ spr: env, from, to, t0: performance.now(), ms: 620 });
    }
    return;
  }
  if (ev.status === "rejected") {
    if (at && (trace.header.agents || []).includes(ev.actor)) burst(at, 0xf0796b, 4, 9);
    return;
  }
  if (ev.status === "aborted" && at) { burst(at, 0xf0c46c, 5, 10); return; }
  if (ev.status !== "accepted" && ev.status !== "system" && ev.status !== "progress") return;

  // floating deltas: the game-feel bread and butter (+2 iron_plate, -1 hp…)
  const d = ev.delta || {};
  let popped = 0;
  for (const [id, fld, amt] of d.inc || []) {
    if (popped >= 3 || !amt || fld === "onboard") continue;
    const pos = spritePos(id);
    if (!pos) continue;
    floatText(`${amt > 0 ? "+" : ""}${amt} ${fld}`, pos, amt > 0 ? 0x5fd68a : 0xf0796b);
    popped++;
  }
  switch (ev.action) {
    case "repair": if (at) burst(at, 0xf0c46c, 8, 14); break;
    case "sabotage": if (at) { burst(at, 0xf0796b, 10, 16); shakeAmp = 6; } break;
    case "strike": if (at) { burst(at, 0xffffff, 7, 12); shakeAmp = Math.max(shakeAmp, 4); } break;
    case "challenge": if (at) floatText("⚔️ battle!", at, 0xf0c46c); break;
    case "gather": if (at) burst(at, 0x9ab0c8, 6, 10); break;
    case "build": if (at) { burst(at, 0x53d0f0, 10, 16); shakeAmp = Math.max(shakeAmp, 3); } break;
    case "depart": if (at) { burst(at, 0x53d0f0, 12, 20); shakeAmp = Math.max(shakeAmp, 5); } break;
    case "board": break;
    case "say": case "radio": case "call":
      if (at && ev.status === "accepted") floatText("💬", at, 0x53d0f0);
      break;
  }
}

function floatText(text, pos, color) {
  const t = new PIXI.Text(text, { fontSize: 13, fill: color, fontFamily: "Menlo, monospace",
    fontWeight: "700", stroke: 0x070a12, strokeThickness: 4 });
  t.anchor.set(0.5);
  t.position.set(pos.x + (Math.random() - 0.5) * 10, pos.y - 16);
  layers.fx.addChild(t);
  floaters.push({ spr: t, t0: performance.now(), ms: 1100 });
}
function burst(pos, color, n, radius) {
  const parts = [];
  for (let i = 0; i < n; i++) {
    const a = (i / n) * Math.PI * 2 + Math.random() * 0.7;
    parts.push({ a, r0: 3, r1: radius + Math.random() * radius * 0.6, size: 1.6 + Math.random() * 1.8 });
  }
  bursts.push({ pos, color, parts, t0: performance.now(), ms: 480 });
}

function drawEffects(now) {
  const g = layers.fx._g || (layers.fx._g = layers.fx.addChild(new PIXI.Graphics()));
  g.clear();
  bursts = bursts.filter(b => now - b.t0 < b.ms);
  for (const b of bursts) {
    const k = (now - b.t0) / b.ms;
    for (const part of b.parts) {
      const r = b.r0 ?? 0;
      const dist = part.r0 + (part.r1 - part.r0) * (1 - (1 - k) * (1 - k));
      g.beginFill(b.color, (1 - k) * 0.9)
        .drawCircle(b.pos.x + Math.cos(part.a) * dist, b.pos.y + Math.sin(part.a) * dist - k * 6,
                    part.size * (1 - k * 0.5)).endFill();
    }
  }
  floaters = floaters.filter(f => {
    const k = (now - f.t0) / f.ms;
    if (k >= 1) { f.spr.destroy(); return false; }
    f.spr.y -= 0.45; f.spr.alpha = 1 - k * k;
    return true;
  });
  flights = flights.filter(f => {
    const k = (now - f.t0) / f.ms;
    if (k >= 1) { f.spr.destroy(); return false; }
    const mx = (f.from.x + f.to.x) / 2, my = Math.min(f.from.y, f.to.y) - 46;
    f.spr.x = (1 - k) * (1 - k) * f.from.x + 2 * (1 - k) * k * mx + k * k * f.to.x;
    f.spr.y = (1 - k) * (1 - k) * f.from.y + 2 * (1 - k) * k * my + k * k * f.to.y;
    f.spr.rotation = Math.sin(k * 6) * 0.15;
    g.lineStyle(1.2, 0x53d0f0, 0.35 * (1 - k)).moveTo(f.from.x, f.from.y)
      .quadraticCurveTo(mx, my, f.spr.x, f.spr.y);
    return true;
  });
  // StarCraft-style status: progress bar under every acting agent,
  // 💤 on sleepers — the at-a-glance "what is everyone doing right now"
  for (const [id, c] of sprites) {
    if (!c.visible || !c._agent) continue;
    const st = agentStatusAt(id, simT);
    if (c._zzz) c._zzz.visible = st.state === "sleeping";
    if (st.state === "acting") {
      const w = 24, x = c.x - w / 2, y = c.y + 21;
      g.beginFill(0x060a12, 0.85).drawRoundedRect(x - 1, y - 1, w + 2, 5, 2.5).endFill();
      g.beginFill(actionColor(st.action), 0.95)
        .drawRoundedRect(x, y, Math.max(1.5, w * Math.min(1, st.progress)), 3, 1.5).endFill();
    }
  }
  drawTrail(g);

  // selection + follow rings
  const ring = (id, color, pulse) => {
    const c = sprites.get(id);
    if (!c || !c.visible) return;
    const r = 17 + (pulse ? Math.sin(now / 260) * 2.5 : 0);
    g.lineStyle(2, color, 0.85).drawEllipse(c.x, c.y + 8, r, r * 0.45);
  };
  if (selected && selected !== following) ring(selected, 0xffffff, false);
  if (following) ring(following, 0x53d0f0, true);
}

function drawTrail(g) {
  const id = following || selected;
  if (!id) return;
  const c = sprites.get(id);
  if (!c || !c.visible) return;   // aboard a vehicle or gone: no floating trail
  const track = trackOf.get(id);
  if (!track || track.length < 2) return;
  let idx = -1;
  for (let i = 0; i < track.length; i++) { if (track[i].t <= simT) idx = i; else break; }

  // past: solid, fading with age — recent history only
  const past = [];
  for (let i = Math.max(0, idx - 12); i <= idx; i++) {
    if (simT - track[i].t > 45_000) continue;      // ancient history isn't a trail
    const p = layout.get(track[i].place);
    if (p) past.push(p);
  }
  past.push({ x: c.x, y: c.y });
  for (let i = 1; i < past.length; i++) {
    g.lineStyle(3, 0x53d0f0, 0.06 + 0.4 * (i / past.length))
      .moveTo(past[i - 1].x, past[i - 1].y).lineTo(past[i].x, past[i].y);
  }

  // future: ONLY the remainder of the walk in progress — the hops that
  // belong to the current action interval, nothing from later journeys
  const st = agentStatusAt(id, simT);
  if (st.state !== "acting") return;
  let prev = { x: c.x, y: c.y };
  let dest = null;
  for (let i = idx + 1; i < track.length; i++) {
    if (track[i].t > st.t1) break;                 // current plan ends here
    const p = layout.get(track[i].place);
    if (!p) break;                                 // boards a vehicle: stop
    const dx = p.x - prev.x, dy = p.y - prev.y, len = Math.hypot(dx, dy) || 1;
    for (let d = 6; d < len; d += 11)
      g.beginFill(0x8b9cf9, 0.4).drawCircle(prev.x + dx / len * d, prev.y + dy / len * d, 1.7).endFill();
    prev = p; dest = p;
  }
  // destination marker for the current walk
  if (dest) g.lineStyle(1.5, 0x8b9cf9, 0.8).drawCircle(dest.x, dest.y, 6);
}

function ambientTick(now) {
  for (const a of ambient) {
    if (a.kind === "sway") a.spr.rotation = Math.sin(now / 900 + a.phase) * 0.045;
    else a.spr.alpha = a.base.alpha * (0.75 + 0.25 * Math.sin(now / 700 + a.phase));
  }
  for (const [, c] of sprites) {
    if (c._agent && c.visible && !c._tw && c._spr) c._spr.y = Math.sin(now / 620 + c._phase) * 1.6;
  }
  if (shakeAmp > 0.15) {
    app.stage.position.set((Math.random() - 0.5) * shakeAmp, (Math.random() - 0.5) * shakeAmp);
    shakeAmp *= 0.86;
  } else if (app.stage.x !== 0) app.stage.position.set(0, 0);
}

// ------------------------------------------------------------- fog of war
function applyFog() {
  let center = null;
  const sight = Math.max(trace.header.sight || 0, 0);
  if (following && world.ents.get(following)) {
    const place = placeOf(world, following);
    center = place ? layout.get(place) : null;
  }
  const visible = (x, y, space) => {
    if (!center) return true;
    if (space !== center.space) return false;
    const unit = center.tile ? CELL : ROOM_UNIT;
    return Math.max(Math.abs(x - center.x), Math.abs(y - center.y)) <= (sight + 0.5) * unit;
  };
  layers.ground.alpha = center ? 0.42 : 1;
  layers.edges.alpha = center ? 0.3 : 1;
  layers.places.alpha = center ? 0.5 : 1;
  for (const child of layers.deco.children)
    child.alpha = visible(child.x, child.y, spaceAt(child.x)) ? 0.95 : 0.15;
  for (const [id, c] of sprites) {
    if (!c.visible) continue;
    c.alpha = (id === following || visible(c.x, c.y, spaceAt(c.x, c.y))) ? 1 : 0.12;
  }
}
function spaceAt(x, y) {
  for (const box of spaceBoxes)
    if (x >= box.x - CELL && x <= box.x + box.w + CELL &&
        (y === undefined || ((box.y || 0) - CELL <= y && y <= (box.y || 0) + box.h + CELL)))
      return box.name;
  return "";
}

// ----------------------------------------------------------------- camera
function installCamera() {
  let dragging = false, last = null;
  app.view.addEventListener("pointerdown", e => { dragging = true; last = [e.clientX, e.clientY]; });
  window.addEventListener("pointermove", e => {
    if (!dragging) return;
    camera.x += e.clientX - last[0]; camera.y += e.clientY - last[1];
    last = [e.clientX, e.clientY];
    if (following) setFollow(null);
  });
  window.addEventListener("pointerup", () => dragging = false);
  app.view.addEventListener("wheel", e => {
    e.preventDefault();
    const factor = e.deltaY < 0 ? 1.12 : 1 / 1.12;
    const next = Math.min(4.5, Math.max(0.15, camera.scale.x * factor));
    const wx = (e.clientX - camera.x) / camera.scale.x;
    const wy = (e.clientY - camera.y) / camera.scale.y;
    camera.scale.set(next);
    camera.x = e.clientX - wx * next;
    camera.y = e.clientY - wy * next;
    updateLabelVisibility();
  }, { passive: false });
}
function centerCamera() {
  const w = spaceBoxes.reduce((m, b) => Math.max(m, b.x + b.w), 0);
  const h = spaceBoxes.reduce((m, b) => Math.max(m, (b.y || 0) + b.h), 0);
  // reserve space for the side panels and the activity strip so the map
  // never hides behind chrome
  const laneCount = (trace.header.agents || []).length + (trace.header.npcs || []).length;
  const activityH = Math.min(laneCount * LANE_H, 150) + 92;
  const leftR = 350, rightR = 290, topR = 28, botR = 24 + activityH;
  const fit = Math.min((window.innerWidth - leftR - rightR) / (w + 40),
                       (window.innerHeight - topR - botR) / (h + 40), 1.7);
  camera.scale.set(fit);
  camera.x = leftR + (window.innerWidth - leftR - rightR - w * fit) / 2;
  camera.y = topR + (window.innerHeight - topR - botR - h * fit) / 2;
}
function updateLabelVisibility() {
  const show = camera.scale.x > 0.5;
  for (const [id, c] of sprites) {
    if (!c._label) continue;
    const spotlight = id === selected || id === following;
    c._label.visible = show && (!c._crowded || spotlight || camera.scale.x > 1.5);
  }
}
function followCamera() {
  if (!following) return;
  const c = sprites.get(following);
  if (!c || !c.visible) return;
  const tx = window.innerWidth / 2 - c.x * camera.scale.x;
  const ty = window.innerHeight / 2 - c.y * camera.scale.y;
  camera.x += (tx - camera.x) * 0.08;
  camera.y += (ty - camera.y) * 0.08;
}

// -------------------------------------------------------------- event list
const EV_ICON = { deliver: "✉️", rejected: "✕", aborted: "⚠", system: "⚙", hop: "·", ok: "▸" };
let lastListIdx = -2, listAutoScroll = true;

function classifyEvent(ev) {
  if (ev.action === "__deliver__") return "deliver";
  if (ev.status === "rejected") return "rejected";
  if (ev.status === "aborted") return "aborted";
  if (ev.status === "system") return "system";
  if (ev.status === "progress") return ev.reason === "started" ? "ok" : "hop";
  return "ok";
}
function eventRowHTML(ev, idx) {
  const kind = classifyEvent(ev);
  const cls = { deliver: "msg", rejected: "rej", aborted: "abort", system: "sys", hop: "hop", ok: "" }[kind];
  let text;
  if (kind === "deliver") {
    const body = String(ev.args.body ?? "");
    text = `<b>${esc(ev.actor)}</b> → ${esc(ev.args.to)}: “${esc(body.length > 46 ? body.slice(0, 45) + "…" : body)}”`;
  } else if (kind === "system") {
    text = `<b>${esc(ev.actor.replace("process:", ""))}</b> ${esc(ev.action)}`;
  } else {
    const args = Object.values(ev.args || {}).map(v => {
      let s = typeof v === "string" ? v : JSON.stringify(v);
      return s.length > 26 ? s.slice(0, 25) + "…" : s;
    }).filter(Boolean).join(", ");
    const reason = ev.reason && ev.reason !== "started" ? ` <i>${esc(ev.reason)}</i>` : (ev.reason === "started" ? "…" : "");
    text = `<b>${esc(ev.actor)}</b> ${esc(ev.action)}` +
           (args ? ` <span class="args">${esc(args)}</span>` : "") + reason;
  }
  return `<div class="ev-row ${cls}" data-i="${idx}" data-t="${ev.t}">
    <span class="t">${(ev.t / 1000).toFixed(1)}</span><span class="ic">${EV_ICON[kind]}</span>
    <span class="tx">${text}</span></div>`;
}
function buildEventList() {
  const list = document.getElementById("eventlist");
  list.innerHTML = trace.events.map((ev, i) => eventRowHTML(ev, i)).join("");
  list.dataset.built = "1";
  document.getElementById("evcount").textContent = `${trace.events.length} total · click to jump`;
  const roster = new Set((trace.header.agents || []).concat(trace.header.npcs || []));
  list.addEventListener("click", e => {
    const row = e.target.closest(".ev-row");
    if (!row) return;
    setPlaying(false);
    liveEdge = false;
    setTime(Number(row.dataset.t), { silent: true });
    const ev = trace.events[Number(row.dataset.i)];
    if (ev && roster.has(ev.actor)) select(ev.actor);   // focus the person on the right
  });
  list.addEventListener("pointerenter", () => listAutoScroll = false);
  list.addEventListener("pointerleave", () => listAutoScroll = true);
}
function appendEventRow(ev, idx) {
  const list = document.getElementById("eventlist");
  list.insertAdjacentHTML("beforeend", eventRowHTML(ev, idx));
  document.getElementById("evcount").textContent = `${trace.events.length} total · click to jump`;
}
function syncEventList() {
  const idx = appliedCount - 1;
  if (idx === lastListIdx) return;
  const list = document.getElementById("eventlist");
  const rows = list.children;
  const lo = Math.max(0, Math.min(idx, lastListIdx)), hi = Math.min(rows.length - 1, Math.max(idx, lastListIdx < -1 ? rows.length - 1 : lastListIdx));
  for (let i = (lastListIdx < 0 ? 0 : lo); i <= (lastListIdx < 0 ? rows.length - 1 : hi); i++) {
    if (!rows[i]) continue;
    rows[i].classList.toggle("future", i > idx);
    rows[i].classList.toggle("current", i === idx);
  }
  lastListIdx = idx;
  if (listAutoScroll && rows[Math.max(0, idx)])
    rows[Math.max(0, idx)].scrollIntoView({ block: "center" });
}

// ------------------------------------------------------------------ panels
function layoutPanels() {
  const hud = document.getElementById("hud");
  document.getElementById("eventspanel").style.top = (hud.offsetHeight + 24) + "px";
}

function stepWake(dir) {
  // walk the selected agent's wakes one by one: each stop shows exactly what
  // they observed and what they decided at that moment
  if (!selected) return;
  const wakes = trace.wakes.get(selected) || [];
  if (!wakes.length) return;
  let idx = -1;
  for (let i = 0; i < wakes.length; i++) { if (wakes[i].t <= simT) idx = i; else break; }
  const next = Math.min(wakes.length - 1, Math.max(0, idx + dir));
  setPlaying(false);
  liveEdge = false;
  setTime(wakes[next].t, { silent: true });
}

function latestWake(agent, t) {
  const list = trace.wakes.get(agent);
  if (!list) return null;
  let best = null;
  for (const wake of list) { if (wake.t <= t) best = wake; else break; }
  return best;
}

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, c =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

// observation text -> lightly structured HTML
function formatObs(text) {
  if (!text) return '<span class="obs-dim">(no observation text recorded)</span>';
  const inline = s => esc(s).replace(/\[([\w:.,\- ]+)\]/g, '<span class="obs-id">$1</span>');
  const lines = text.split("\n");
  let html = "", i = 0;
  while (i < lines.length) {
    const line = lines[i];
    if (i === 0 && line.startsWith("[t=")) {
      html += `<span class="obs-head">${inline(line).replace(/^\[t=([^\]]+)\]/, '<span class="obs-t">t=$1</span>')}</span>\n`;
    } else if (/^Map \(@ is you\):/.test(line)) {
      html += `<span class="obs-section">Minimap · @ is you</span>`;
      let rows = [];
      i++;
      while (i < lines.length && lines[i].startsWith("  ")) { rows.push(lines[i].slice(2)); i++; }
      // trim blank edges (off-grid padding) while keeping alignment
      while (rows.length && !rows[0].trim()) rows.shift();
      while (rows.length && !rows[rows.length - 1].trim()) rows.pop();
      const lead = Math.min(...rows.filter(r => r.trim()).map(r => r.match(/^ */)[0].length), 99);
      rows = rows.map(r => esc(r.slice(lead).replace(/ +$/, "")));
      html += `<span class="obs-map">${rows.join("\n") || "·"}</span>`;
      continue;
    } else if (/^(Goals|You see|Messages|Recently|Actions available):\s*$/.test(line)) {
      html += `<span class="obs-section">${esc(line.replace(":", ""))}</span>`;
    } else if (line.startsWith("  - ")) {
      let item = line.slice(4);
      let body;
      if (/^[a-z_][\w.]*\(/.test(item)) {   // an action signature
        const paren = item.indexOf("(");
        const dash = item.indexOf(" — ");
        const sig = dash >= 0 ? item.slice(0, dash) : item;
        const desc = dash >= 0 ? item.slice(dash) : "";
        body = `<span class="obs-act">${esc(sig.slice(0, paren))}</span>${inline(sig.slice(paren))}` +
               (desc ? `<span class="obs-dim">${inline(desc)}</span>` : "");
      } else {
        body = inline(item).replace(/— CLOSED[^<]*/g, m => `<span class="obs-closed">${m}</span>`);
      }
      html += `<span class="obs-item">${body}</span>`;
    } else if (/^\(woken by:/.test(line) || line === "Reply with one action, or wait.") {
      html += `<span class="obs-dim">${esc(line)}</span>\n`;
    } else {
      const m = line.match(/^(You carry|Exits|Goal)(:| )/);
      html += (m ? `<span class="obs-section">${esc(m[1])}</span> ` : "") +
              inline(m ? line.slice(m[1].length + 1).trim() : line).replace(/— CLOSED[^<,;.]*/g,
                x => `<span class="obs-closed">${x}</span>`) + "\n";
    }
    i++;
  }
  return html;
}


const WAKE_ICON = {
  message: "\u2709", sleep_complete: "\u23f0", lane_free: "\u00b7",
  action_accepted: "\u25b8", action_completed: "\u2714", rejection: "\u2715",
  heartbeat: "\u2661", start: "\u25cf",
};
function wakeIcon(reason) { return WAKE_ICON[reason] || "\u00b7"; }

function currentWakeIndex(id, t) {
  const wakes = trace.wakes.get(id) || [];
  let idx = -1;
  for (let i = 0; i < wakes.length; i++) { if (wakes[i].t <= t) idx = i; else break; }
  return idx;
}

// while acting: the wake whose decision launched the current action
function originWakeIndex(id, st) {
  if (!st || st.state !== "acting") return -1;
  const wakes = trace.wakes.get(id) || [];
  for (let i = wakes.length - 1; i >= 0; i--) {
    const w = wakes[i];
    if (w.t > st.t0) continue;
    if (w.decision && w.decision.kind === "act" && w.decision.name === st.action
        && String(w.outcome || "").startsWith("started")) return i;
    if (w.t < st.t0) break;
  }
  // fallback: latest wake at or before the action started
  return currentWakeIndex(id, st.t0);
}

function inspectorLiveHTML(ent, isGone) {
  let html = `<div class="insp-head"><span class="insp-kind">${esc(ent.kind)}</span>` +
    `<b>${esc(ent.name || ent.id)}</b><span class="insp-id">${esc(ent.id)}</span><span class="insp-btns">`;
  if (ent.kind === "agent" && !isGone)
    html += `<button class="mini ${following === selected ? "on" : ""}" ` +
      `onclick="toggleFollowSelected()">` +
      `${following === selected ? "\u25cf following" : "\u25ce follow"}</button>`;
  html += `<button class="mini" onclick="select(null)">\u2715</button></span></div>`;

  html += `<div class="kv">`;
  if (ent.template) html += `<span class="k">template</span><span class="v">${esc(ent.template)}</span>`;
  if (!isGone) {
    const place = placeOf(world, selected);
    const container = world.containerOf.get(selected);
    const carried = [...world.rels.values()].filter(r => r.kind === "holds" && r.src === selected).map(r => r.dst);
    if (place) html += `<span class="k">at</span><span class="v"><b>${esc(place)}</b>` +
      (container && container !== place ? ` <span class="obs-dim">(aboard ${esc(container)})</span>` : "") + `</span>`;
    if (carried.length) html += `<span class="k">carries</span><span class="v">${carried.map(esc).join(", ")}</span>`;
    for (const [k, v] of Object.entries(ent.state || {})) {
      if (k.startsWith("_")) continue;
      html += `<span class="k">${esc(k)}</span><span class="v"><b>${esc(JSON.stringify(v))}</b></span>`;
    }
  }
  html += `</div>`;
  if (ent.kind === "agent") html += statusCardHTML(ent.id);
  return html;
}

// the NOW card: at any instant an agent is exactly one of
// acting · sleeping · idle · gone — say which, loudly, with progress
function statusCardHTML(id) {
  const st = agentStatusAt(id, simT);
  const wakes = trace.wakes.get(id) || [];
  const wi = currentWakeIndex(id, simT);
  if (st.state === "acting") {
    const hex = "#" + actionColor(st.action).toString(16).padStart(6, "0");
    const pct = Math.round(st.progress * 100);
    const args = Object.values(st.args || {}).map(String).join(", ");
    return `<div class="now-card acting">
      <div class="now-line">\u26a1 <b>${esc(st.action)}</b>` +
      (args ? ` <span class="args">${esc(args.length > 34 ? args.slice(0, 33) + "\u2026" : args)}</span>` : "") +
      `<span class="nr">${((st.t1 - simT) / 1000).toFixed(1)}s left</span></div>
      <div class="now-bar"><i style="width:${pct}%; background:${hex}"></i></div>
      <div class="now-sub">busy since t=${(st.t0 / 1000).toFixed(1)}s \u00b7 ` +
      (originWakeIndex(id, st) >= 0
        ? `launched by <a class="lnk" onclick="jumpWake(${originWakeIndex(id, st)})">wake ${originWakeIndex(id, st) + 1}/${wakes.length} (t=${(wakes[originWakeIndex(id, st)].t / 1000).toFixed(1)}s)</a> \u00b7 `
        : "") + `decides again when done</div>
      </div>`;
  }
  if (st.state === "sleeping") {
    const pct = Math.round(((simT - st.t0) / (st.t1 - st.t0)) * 100);
    return `<div class="now-card sleeping">
      <div class="now-line">\ud83d\udca4 <b>sleeping</b><span class="nr">wakes at t=${(st.t1 / 1000).toFixed(1)}s \u00b7 ${((st.t1 - simT) / 1000).toFixed(1)}s left</span></div>
      <div class="now-bar"><i style="width:${pct}%; background:#46546f"></i></div>
      <div class="now-sub">chose to wait \u00b7 a message would wake them early</div>
      </div>`;
  }
  if (st.state === "gone") {
    const at = goneAt.get(id);
    return `<div class="now-card gone">
      <div class="now-line">\ud83d\udc80 <b>gone</b><span class="nr">left the world at t=${at != null ? (at / 1000).toFixed(1) : "?"}s</span></div>
      <div class="now-sub">despawned (evacuated, consumed, or defeated) \u00b7 their trajectory below is complete</div>
      </div>`;
  }
  const next = wakes[wi + 1];
  return `<div class="now-card idle">
    <div class="now-line">\u25cb <b>idle</b><span class="nr">${next ? `next wake t=${(next.t / 1000).toFixed(1)}s` : "no more wakes"}</span></div>
    <div class="now-sub">nothing in progress \u00b7 waiting for something to react to</div>
    </div>`;
}

let tlHover = false;
function toggleFollowSelected() {
  setFollow(following === selected ? null : selected);
}

function jumpWake(i) {
  const wakes = trace.wakes.get(selected) || [];
  if (!wakes[i]) return;
  setPlaying(false);
  liveEdge = false;
  setTime(wakes[i].t, { silent: true });
}

// one integrated trajectory: every wake is a row; the row governing "now"
// expands in place with the full observation + decision
function syncWakeTimeline(ent) {
  const tl = document.getElementById("insptl");
  const panel = document.getElementById("inspector");
  const wakes = trace.wakes.get(ent.id) || [];
  const wi = currentWakeIndex(ent.id, simT);
  const oi = originWakeIndex(ent.id, agentStatusAt(ent.id, simT));
  const key = `${ent.id}:${wi}:${oi}:${wakes.length}`;
  if (panel.dataset.tlkey === key) return;
  const changedAgent = !String(panel.dataset.tlkey).startsWith(ent.id + ":");
  const oldList = tl.querySelector(".insp-timeline");
  const keep = oldList && !changedAgent ? oldList.scrollTop : 0;

  const rows = wakes.map((w, i) => {
    const cur = i === wi;
    const fut = w.t > simT;
    const d = w.decision || {};
    let what = "\u00b7 wait";
    if (d.kind === "act") {
      const argstr = Object.values(d.args || {}).map(String).join(", ");
      what = `<b>${esc(d.name)}</b>${argstr ? " " + esc(argstr.length > 26 ? argstr.slice(0, 25) + "\u2026" : argstr) : ""}`;
    } else if (d.kind === "sleep") what = `\ud83d\udca4 ${((d.ms || 0) / 1000).toFixed(0)}s`;
    const bad = (w.outcome || "").startsWith("rejected");
    const head = `<div class="wk ${cur ? "now" : ""} ${fut ? "future" : ""} ${i === oi && !cur ? "origin" : ""}" ` +
      `onclick="jumpWake(${i})" ${i === oi ? 'title="this wake launched the current action"' : ""}>` +
      `<span class="chev">${cur ? "\u25be" : "\u25b8"}</span><span class="t">${(w.t / 1000).toFixed(1)}</span>` +
      `<span class="why" title="woken by ${esc(w.reason)}">${wakeIcon(w.reason)}</span>` +
      `<span class="d">${what}</span><span class="o ${bad ? "bad" : ""}">${bad ? "\u2715" : ""}</span></div>`;
    if (!cur) return head;
    return head + `<div class="wk-detail">` +
      `<div class="obs-title">input \u2014 what they observed</div>` +
      `<div class="obs">${formatObs(w.text)}</div>` +
      `<div class="obs-title">output \u2014 what they decided</div>` + decisionHTML(w) +
      `</div>`;
  });

  tl.innerHTML = `<div class="obs-title">trajectory ` +
    `<span class="r">${wakes.length} wakes \u00b7 every row jumps</span>` +
    `<span class="wakenav"><button class="mini" onclick="stepWake(-1)" title="previous wake ([)">\u25c0</button>` +
    `<span class="wn">${wi + 1}/${wakes.length}</span>` +
    `<button class="mini" onclick="stepWake(1)" title="next wake (])">\u25b6</button></span></div>` +
    `<div class="insp-timeline">${rows.join("")}</div>`;
  panel.dataset.tlkey = key;
  const list = tl.querySelector(".insp-timeline");
  list.scrollTop = keep;
  list.addEventListener("pointerenter", () => tlHover = true);
  list.addEventListener("pointerleave", () => tlHover = false);
  if (!tlHover) {
    const now = list.querySelector(".wk.now");
    if (now) now.scrollIntoView({ block: "nearest" });
  }
}

function fixtureActivityHTML() {
  const rows = [];
  for (let i = Math.max(0, appliedCount - 400); i < appliedCount; i++) {
    const ev = trace.events[i];
    if (ev.actor === selected || (ev.args && (ev.args.target === selected || ev.args.to === selected ||
        ev.args.item === selected || ev.args.vehicle === selected || ev.args.node === selected ||
        ev.args.source === selected || ev.args.fixture === selected)))
      rows.push(`<div class="row clickable" onclick="setPlaying(false); setTime(${ev.t}, {silent: true})">` +
        `t=${(ev.t / 1000).toFixed(1)} <b>${esc(ev.actor)}</b> ${esc(ev.action)} ${esc(ev.status)}</div>`);
  }
  return `<div class="obs-title">recent activity <span class="r">click to jump</span></div>` +
    `<div class="insp-events">${rows.slice(-60).join("") || '<span class="obs-dim">quiet so far.</span>'}</div>`;
}

function decisionHTML(wake) {
  if (!wake || !wake.decision) return "";
  const d = wake.decision;
  let inner;
  if (d.kind === "act") {
    const args = Object.entries(d.args || {})
      .map(([k, v]) => `${esc(k)}: <b>${esc(typeof v === "string" ? v : JSON.stringify(v))}</b>`)
      .join(", ");
    inner = `<span class="dc act">▸ ${esc(d.name)}</span>` + (args ? `<span class="dc-args">${args}</span>` : "");
  } else if (d.kind === "sleep") {
    inner = `<span class="dc sleep">⏸ wait ${((d.ms || 0) / 1000).toFixed(0)}s</span>`;
  } else {
    inner = `<span class="dc idle">· no action</span>`;
  }
  let badge = "";
  if (wake.outcome) {
    const bad = wake.outcome.startsWith("rejected");
    let label = wake.outcome;
    const started = label.match(/^started:(\d+)ms$/);
    if (started) label = `⏱ ${(Number(started[1]) / 1000).toFixed(1)}s`;
    badge = `<span class="dc-outcome ${bad ? "bad" : "ok"}">${esc(label)}</span>`;
  }
  return `<div class="decided">${inner}${badge}</div>`;
}

function select(id) {
  selected = id;
  syncPanels(true);
  updateLabelVisibility();
}
function setFollow(id) {
  following = id;
  document.querySelectorAll(".agent-row").forEach(el =>
    el.classList.toggle("selected", el.dataset.agent === id));
  applyFog();
  syncPanels(true);
  updateLabelVisibility();
}
window.select = select;
window.setFollow = setFollow;

function toast(message, fail) {
  const el = document.createElement("div");
  el.className = "toast" + (fail ? " fail" : "");
  el.textContent = message;
  document.getElementById("toasts").appendChild(el);
  setTimeout(() => el.remove(), 4200);
}

let lastPanelSync = 0;
function syncPanels(force) {
  // the clock and scrub thumb track every frame; everything below rebuilds
  // DOM and redraws canvases, which at 60fps is what makes playback drag —
  // throttle it during playback, refresh instantly on interaction
  document.getElementById("clock").textContent = "t=" + (simT / 1000).toFixed(1) + "s";
  const scrub = document.getElementById("scrub");
  if (document.activeElement !== scrub) scrub.value = simT;
  drawLanes();      // cheap after offscreen caching: blit + dim + playhead
  drawDensity();
  const wall = performance.now();
  if (!force && playing && wall - lastPanelSync < 200) return;
  lastPanelSync = wall;

  // goals
  let goalsView = [];
  for (const g of trace.goals) { if (g.t <= simT) goalsView = g.goals; else break; }
  document.getElementById("goals").innerHTML = goalsView.map(g => {
    let prog = "";
    if (g.progress && g.progress.current != null)
      prog = ` <span class="prog">[${g.progress.current}/${g.progress.target}]</span>`;
    let lock = "";
    if (g.public === false) lock = `<span class="lock" title="hidden from all agents">🔒</span>`;
    else if (g.audience) lock = `<span class="lock" title="secret brief — only ${esc(g.audience.join(", "))} sees this">🎭</span>`;
    return `<div class="goal"><span class="chip ${g.status}">${g.status}</span>` +
           `<span>${esc(g.description || g.id)}${prog}</span>${lock}</div>`;
  }).join("");

  // roster: live status derived from the interval index, never stale
  const rows = [];
  const counts = { acting: 0, idle: 0, sleeping: 0, gone: 0 };
  const doing = new Map();
  for (const id of (trace.header.agents || []).concat(trace.header.npcs || [])) {
    const ent = world.ents.get(id);
    const npc = (trace.header.npcs || []).includes(id);
    const st = ent ? agentStatusAt(id, simT) : { state: "gone" };
    counts[st.state]++;
    let dot = "#46546f", dotCls = "", status = st.state;
    if (st.state === "acting") {
      counts.acting--; counts.acting++;
      doing.set(st.action, (doing.get(st.action) || 0) + 1);
      const hex = "#" + actionColor(st.action).toString(16).padStart(6, "0");
      dot = hex; dotCls = "acting";
      status = `${st.action} · ${((st.t1 - simT) / 1000).toFixed(1)}s`;
    } else if (st.state === "sleeping") { status = "💤"; }
    else if (st.state === "idle") { status = "·"; }
    else { status = "gone"; }
    const glyph = ent ? (glyphFor(ent).sprite || "🙂") : "💀";
    rows.push(`<div class="agent-row ${npc ? "npc" : ""} ${id === following ? "selected" : ""}"
      data-agent="${esc(id)}">
      <i class="dot ${dotCls}" style="background:${dot}; color:${dot}"></i>
      <span class="glyph">${esc(glyph)}</span><span class="name">${esc(ent ? ent.name : id)}</span>
      <span class="status">${esc(status)}</span></div>`);
  }
  const rosterEl = document.getElementById("agents");
  const rosterScroll = rosterEl.scrollTop;
  rosterEl.innerHTML = rows.join("");
  rosterEl.scrollTop = rosterScroll;

  // world-state summary: the "what is my army doing" line
  const top = [...doing.entries()].sort((a, b) => b[1] - a[1]).slice(0, 3)
    .map(([a, n]) => `${esc(a)}×${n}`).join(" · ");
  document.getElementById("popstats").innerHTML =
    `<span class="sact">⚡ <b>${counts.acting}</b> acting</span>` +
    `<span>💤 <b>${counts.sleeping}</b></span>` +
    `<span>○ <b>${counts.idle}</b> idle</span>` +
    (counts.gone ? `<span class="sgone">💀 <b>${counts.gone}</b> gone</span>` : "") +
    (top ? `<span>${top}</span>` : "");

  // inspector — a unit panel: live NOW card on top, then the agent's whole
  // trajectory as one expandable timeline (every row clickable)
  const panel = document.getElementById("inspector");
  const genesisEnt = selected
    ? (trace.genesis.entities.find(e => e.id === selected) || null) : null;
  const ent = selected ? (world.ents.get(selected) || genesisEnt) : null;
  const isGone = !!(selected && !world.ents.get(selected) && genesisEnt);
  document.body.classList.toggle("inspecting", !!ent);
  if (!ent) {
    panel.dataset.for = "";
  } else {
    if (panel.dataset.for !== selected) {
      panel.innerHTML = `<div id="insplive"></div><div id="insptl"></div>`;
      panel.dataset.for = selected;
      panel.dataset.tlkey = "";
      panel.scrollTop = 0;
    }
    document.getElementById("insplive").innerHTML = inspectorLiveHTML(ent, isGone);
    if (ent.kind === "agent") syncWakeTimeline(ent);
    else document.getElementById("insptl").innerHTML = fixtureActivityHTML();
  }

  syncEventList();
  layoutPanels();
}

// --------------------------------------------------------- timeline density
let densityCache = null;
function drawDensity() {
  // event-density histogram + time ruler + playhead, sharing the exact
  // x-mapping of the agent lanes above it (both start at LANE_LABEL)
  const canvas = document.getElementById("density");
  if (!canvas || !trace.maxT) return;
  const cssW = canvas.offsetWidth || 600, cssH = canvas.offsetHeight || 34;
  if (canvas.width !== cssW * 2) { canvas.width = cssW * 2; canvas.height = cssH * 2; }
  const ctx = canvas.getContext("2d");
  ctx.setTransform(2, 0, 0, 2, 0, 0);
  ctx.clearRect(0, 0, cssW, cssH);
  const histH = cssH - 13;

  // binning walks every event — cache it; only new events or a resize rebin
  const nBins = Math.max(40, Math.floor(cssW / 4));
  let bins;
  if (densityCache && densityCache.n === trace.events.length && densityCache.len === nBins) {
    bins = densityCache.bins;
  } else {
    bins = new Array(nBins).fill(0);
    for (const ev of trace.events) {
      if (ev.status === "progress" && ev.reason !== "started") continue;
      bins[Math.min(bins.length - 1, Math.floor(ev.t / trace.maxT * bins.length))]++;
    }
    densityCache = { n: trace.events.length, len: nBins, bins };
  }
  const peak = Math.max(1, ...bins);
  const bw = cssW / bins.length;
  for (let i = 0; i < bins.length; i++) {
    if (!bins[i]) continue;
    const filled = (i + 0.5) / bins.length * trace.maxT <= simT;
    const h = 3 + (histH - 4) * Math.sqrt(bins[i] / peak);
    ctx.fillStyle = filled ? "rgba(83, 208, 240, 0.7)" : "rgba(83, 208, 240, 0.22)";
    ctx.fillRect(i * bw + 0.5, histH - h, Math.max(1.5, bw - 1.5), h);
  }

  // ruler: baseline + labels at sensible intervals
  ctx.strokeStyle = "rgba(38, 51, 82, 0.9)";
  ctx.beginPath(); ctx.moveTo(0, histH + 0.5); ctx.lineTo(cssW, histH + 0.5); ctx.stroke();
  const spanS = trace.maxT / 1000;
  const step = [1, 2, 5, 10, 15, 30, 60, 120, 300].find(s => spanS / s <= 12) || 600;
  ctx.font = "9px Menlo, monospace";
  ctx.fillStyle = "rgba(143, 160, 192, 0.85)";
  for (let s = 0; s <= spanS; s += step) {
    const x = s / spanS * cssW;
    ctx.fillRect(x, histH, 1, 3);
    if (x < cssW - 24) ctx.fillText(s + "s", x + 3, cssH - 2);
  }

  // playhead, aligned with the lanes' playhead
  const px = simT / trace.maxT * cssW;
  ctx.fillStyle = "rgba(83, 208, 240, 0.95)";
  ctx.fillRect(px - 0.5, 0, 1.5, histH);
}

// ---------------------------------------------- status engine & trajectories
let laneById = new Map();
let goneAt = new Map();     // agent -> despawn time
let trackOf = new Map();    // agent -> [{t, place}] placement history

function buildTracks() {
  goneAt = new Map(); trackOf = new Map();
  const agents = new Set((trace.header.agents || []).concat(trace.header.npcs || []));
  const w0 = freshWorld();
  for (const id of agents) {
    const place = placeOf(w0, id);
    if (place) trackOf.set(id, [{ t: 0, place }]);
  }
  for (const ev of trace.events) {
    const d = ev.delta || {};
    for (const r of d["rel+"] || []) {
      if (r.kind !== "at" || !agents.has(r.src)) continue;
      if (!trackOf.has(r.src)) trackOf.set(r.src, []);
      trackOf.get(r.src).push({ t: ev.t, place: r.dst });
    }
    for (const id of d.despawn || [])
      if (agents.has(id) && !goneAt.has(id)) goneAt.set(id, ev.t);
  }
}

// at time t an agent is exactly one of: gone · acting · sleeping · idle
function agentStatusAt(id, t) {
  // called per agent per FRAME (progress bars, roster) — bars are sorted by
  // t0, so binary-search instead of scanning the agent's whole history
  if (goneAt.has(id) && t >= goneAt.get(id)) return { state: "gone" };
  const lane = laneById.get(id);
  if (lane) {
    const bars = lane.bars;
    let lo = 0, hi = bars.length;              // first bar with t0 > t
    while (lo < hi) { const m = (lo + hi) >> 1; if (bars[m].t0 <= t) lo = m + 1; else hi = m; }
    // overlap depth is tiny (body + voice lanes), so a short backward scan
    for (let i = lo - 1; i >= 0 && i >= lo - 8; i--) {
      const bar = bars[i];
      if (t >= bar.t0 && t < bar.t1) {
        if (bar.kind === "sleep") return { state: "sleeping", t0: bar.t0, t1: bar.t1 };
        return { state: "acting", action: bar.action, args: bar.args, t0: bar.t0, t1: bar.t1,
                 progress: (t - bar.t0) / (bar.t1 - bar.t0) };
      }
    }
  }
  return { state: "idle" };
}

// ------------------------------------------------------------ agent lanes
let laneData = [];
const LANE_H = 15, LANE_LABEL = 92;

function actionColor(action) {
  return hslToHex(hash32(action) % 360, 55, 55);
}
function buildLanes() {
  const agents = (trace.header.agents || []).concat(trace.header.npcs || []);
  const byActor = new Map(agents.map(a => [a, { bars: [], ticks: [] }]));
  const open = new Map();
  for (const ev of trace.events) {
    const lane = byActor.get(ev.actor);
    if (!lane) continue;
    if (ev.status === "progress") {
      if (ev.reason === "started") open.set(ev.actor, { t0: ev.t, action: ev.action, args: ev.args });
      continue;
    }
    if (ev.status === "accepted" || ev.status === "aborted") {
      const o = open.get(ev.actor);
      if (o && o.action === ev.action) {
        lane.bars.push({ t0: o.t0, t1: Math.max(ev.t, o.t0 + 1), action: ev.action,
                         kind: ev.status, args: o.args });
        open.delete(ev.actor);
      } else {
        lane.ticks.push({ t: ev.t, kind: "instant", action: ev.action });
      }
    } else if (ev.status === "rejected") {
      lane.ticks.push({ t: ev.t, kind: "rej" });
    }
  }
  for (const [actor, o] of open) {
    const lane = byActor.get(actor);
    if (lane) lane.bars.push({ t0: o.t0, t1: trace.maxT, action: o.action, kind: "open", args: o.args });
  }
  for (const [agent, wakes] of trace.wakes) {
    const lane = byActor.get(agent);
    if (!lane) continue;
    for (const w of wakes) {
      if (w.decision && w.decision.kind === "sleep")
        lane.bars.push({ t0: w.t, t1: Math.min(trace.maxT, w.t + (w.decision.ms || 0)),
                         action: "sleep", kind: "sleep" });
      else if (!w.decision || w.decision.kind !== "act")
        lane.ticks.push({ t: w.t, kind: "wake" });
    }
  }
  laneData = agents.map(id => {
    const ent = trace.genesis.entities.find(e => e.id === id);
    return { id, name: ent && ent.name !== id ? ent.name : id, ...byActor.get(id) };
  });
  laneById = new Map(laneData.map(l => [l.id, l]));
  buildTracks();

  // legend: every durative action present, with its lane color
  const actions = new Set();
  for (const lane of laneData)
    for (const bar of lane.bars) if (bar.kind !== "sleep") actions.add(bar.action);
  const chips = [...actions].sort().slice(0, 8).map(a => {
    const c = actionColor(a);
    const hex = "#" + c.toString(16).padStart(6, "0");
    return `<span class="lg"><i style="background:${hex}"></i>${esc(a)}</span>`;
  });
  chips.push(`<span class="lg"><i style="background:#46546f"></i>sleep</span>`);
  chips.push(`<span class="lg" style="color:var(--ok)">◆ instant</span>`);
  chips.push(`<span class="lg" style="color:var(--rej)">✕ rejected</span>`);
  document.getElementById("actlegend").innerHTML = chips.join("");

  const btn = document.getElementById("collapse");
  btn.onclick = () => {
    const panel = document.getElementById("activity");
    panel.classList.toggle("collapsed");
    btn.textContent = panel.classList.contains("collapsed") ? "⌃" : "⌄";
  };
  const canvas = document.getElementById("lanes");
  canvas.addEventListener("click", e => {
    const rect = canvas.getBoundingClientRect();
    const x = e.clientX - rect.left, y = e.clientY - rect.top;
    if (x <= LANE_LABEL) {
      const lane = laneData[Math.floor(y / LANE_H)];
      if (lane) { select(lane.id); setFollow(lane.id); }
      return;
    }
    setPlaying(false);
    liveEdge = false;
    setTime((x - LANE_LABEL) / (rect.width - LANE_LABEL) * trace.maxT, { silent: true });
  });
  canvas.addEventListener("mousemove", e => {
    const rect = canvas.getBoundingClientRect();
    const x = e.clientX - rect.left, y = e.clientY - rect.top;
    const lane = laneData[Math.floor(y / LANE_H)];
    if (!lane || x <= LANE_LABEL) { canvas.title = lane ? lane.name : ""; return; }
    const t = (x - LANE_LABEL) / (rect.width - LANE_LABEL) * trace.maxT;
    const bar = lane.bars.find(b => t >= b.t0 && t <= b.t1);
    if (bar) {
      const argstr = bar.args ? Object.values(bar.args).map(String).join(", ") : "";
      canvas.title = `${lane.name} — ${bar.action}${argstr ? " (" + argstr + ")" : ""}` +
        ` · ${((bar.t1 - bar.t0) / 1000).toFixed(1)}s · t=${(bar.t0 / 1000).toFixed(1)}–${(bar.t1 / 1000).toFixed(1)}s` +
        (bar.kind === "aborted" ? " · ABORTED" : "");
    } else {
      canvas.title = `${lane.name} — ${agentStatusAt(lane.id, t).state} at t=${(t / 1000).toFixed(1)}s`;
    }
  });
}

let laneCache = null;   // offscreen render of every lane, fully "past"-styled
function drawLanes() {
  const canvas = document.getElementById("lanes");
  if (!canvas || !laneData.length || !trace.maxT) return;
  const cssWidth = canvas.parentElement.clientWidth || 600;
  const cssHeight = laneData.length * LANE_H;
  if (canvas.width !== cssWidth * 2 || canvas.height !== cssHeight * 2) {
    canvas.width = cssWidth * 2; canvas.height = cssHeight * 2;
    canvas.style.height = cssHeight + "px";
  }
  const ctx = canvas.getContext("2d");
  const spanW = cssWidth - LANE_LABEL;
  const px = t => LANE_LABEL + (t / trace.maxT) * spanW;

  // thousands of bars and ticks make a per-frame redraw the single biggest
  // playback cost at crowd scale — render them once to an offscreen canvas,
  // then per frame: blit, dim the not-yet-played region, draw the playhead
  const key = `${cssWidth}x${cssHeight}:${laneData.length}:${trace.events.length}:` +
              `${selected || ""}:${following || ""}`;
  if (!laneCache || laneCache.key !== key) {
    const off = document.createElement("canvas");
    off.width = cssWidth * 2; off.height = cssHeight * 2;
    const octx = off.getContext("2d");
    octx.setTransform(2, 0, 0, 2, 0, 0);
    octx.font = "10px Menlo, monospace";
    laneData.forEach((lane, row) => {
      const y = row * LANE_H;
      const mid = y + LANE_H / 2;
      const hot = lane.id === selected || lane.id === following;
      if (hot) { octx.fillStyle = "rgba(83,208,240,0.10)"; octx.fillRect(0, y, cssWidth, LANE_H); }
      octx.fillStyle = hot ? "#53d0f0" : "#8fa0c0";
      let label = lane.name;
      while (label.length > 1 && octx.measureText(label).width > LANE_LABEL - 10) label = label.slice(0, -1);
      octx.fillText(label === lane.name ? label : label + "…", 4, mid + 3.5);
      octx.strokeStyle = "rgba(38,51,82,0.6)";
      octx.beginPath(); octx.moveTo(LANE_LABEL, mid); octx.lineTo(cssWidth, mid); octx.stroke();

      for (const bar of lane.bars) {
        const x0 = px(bar.t0), x1 = Math.max(px(bar.t1), x0 + 2);
        if (bar.kind === "sleep") {
          octx.fillStyle = "rgba(70,84,111,0.45)";
          octx.fillRect(x0, mid - 2, x1 - x0, 4);
        } else {
          const color = actionColor(bar.action);
          const rgb = `${(color >> 16) & 255},${(color >> 8) & 255},${color & 255}`;
          octx.fillStyle = `rgba(${rgb},${bar.kind === "aborted" ? 0.5 : 0.9})`;
          octx.beginPath();
          octx.roundRect(x0, mid - 4.5, x1 - x0, 9, 3);
          octx.fill();
          if (bar.kind === "aborted") {
            octx.fillStyle = "rgba(240,196,108,0.95)";
            octx.fillText("⚠", x1 - 4, mid + 3.5);
          }
        }
      }
      for (const tick of lane.ticks) {
        const x = px(tick.t);
        if (tick.kind === "rej") {
          octx.strokeStyle = "rgba(240,121,107,0.9)";
          octx.beginPath(); octx.moveTo(x - 2.5, mid - 3); octx.lineTo(x + 2.5, mid + 3);
          octx.moveTo(x + 2.5, mid - 3); octx.lineTo(x - 2.5, mid + 3); octx.stroke();
        } else if (tick.kind === "instant") {
          octx.fillStyle = "rgba(95,214,138,0.9)";
          octx.beginPath(); octx.moveTo(x, mid - 4); octx.lineTo(x + 3.5, mid); octx.lineTo(x, mid + 4);
          octx.lineTo(x - 3.5, mid); octx.fill();
        } else {
          octx.fillStyle = "rgba(143,160,192,0.5)";
          octx.fillRect(x - 0.5, mid - 3, 1, 6);
        }
      }
    });
    laneCache = { key, canvas: off };
  }

  ctx.setTransform(1, 0, 0, 1, 0, 0);
  ctx.clearRect(0, 0, canvas.width, canvas.height);
  ctx.drawImage(laneCache.canvas, 0, 0);
  ctx.setTransform(2, 0, 0, 2, 0, 0);
  // dim everything past the playhead (the "future"), keeping labels bright
  const x = px(simT);
  if (x < cssWidth) {
    ctx.fillStyle = "rgba(11, 16, 30, 0.68)";
    ctx.fillRect(Math.max(x, LANE_LABEL), 0, cssWidth - Math.max(x, LANE_LABEL), cssHeight);
  }
  ctx.strokeStyle = "rgba(83,208,240,0.9)";
  ctx.beginPath(); ctx.moveTo(x, 0); ctx.lineTo(x, cssHeight); ctx.stroke();
}

// --------------------------------------------------------------- playback
let lastFrame = performance.now();
function tick(now) {
  const dt = now - lastFrame;
  lastFrame = now;
  if (playing && !live && simT < trace.maxT) {
    setTime(simT + dt * speed);
    if (simT >= trace.maxT) setPlaying(false);
  }
  followCamera();
  drawEffects(now);
  ambientTick(now);
  advancePackAnims(now);
  requestAnimationFrame(tick);
}
function setPlaying(on) {
  playing = on;
  if (!on) syncPanels(true);   // land on fresh panels the moment we pause
  const btn = document.getElementById("play");
  btn.textContent = on ? "⏸" : "▶";
  btn.classList.toggle("on", on);
}
window.setPlaying = setPlaying;
window.setTime = setTime;
function refreshScrubMax() { document.getElementById("scrub").max = trace.maxT; }

window.addEventListener("DOMContentLoaded", () => {
  document.getElementById("play").onclick = () => setPlaying(!playing);
  document.getElementById("scrub").oninput = e => {
    liveEdge = false;
    setPlaying(false);
    setTime(Number(e.target.value), { silent: true });
  };
  document.getElementById("speed").onchange = e => speed = Number(e.target.value);
  document.getElementById("livebadge").onclick = () => { liveEdge = true; setTime(trace.maxT); };
  window.addEventListener("keydown", e => {
    if (e.key === " ") { e.preventDefault(); setPlaying(!playing); }
    if (e.key === "Escape") { setFollow(null); select(null); }
    if (e.key === "ArrowRight") setTime(simT + 1000, { silent: true });
    if (e.key === "ArrowLeft") setTime(simT - 1000, { silent: true });
    if (e.key === "[") stepWake(-1);
    if (e.key === "]") stepWake(1);
  });
  loadTrace();
});
