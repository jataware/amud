# WARREN Design

WARREN (Workbench for Agent Research, Resilience, and Emergent Networks) is a
MUD-inspired, graph-native engine for simulating and evaluating populations
of goal-directed AI agents, with a scenario micro-DSL and a top-down replay
viewer. This document records the architecture decisions and why they were
made; WARREN is the second iteration of this design, rebuilt from scratch
after a full design review of an earlier prototype.

## Foundations carried over from the prototype

- Typed entity/relation graph world; immutable config vs mutable `state`.
- Actions as *proposed* transitions: requirements → write-loci → effects →
  structured deltas; union-find contention grouping; pluggable group resolvers.
- Hash-seeded determinism: world transitions are a pure function of
  (genesis, action stream, seed).
- Temporal policy separated from world semantics (event-driven, bulk-sync,
  random-subset, random-sequential, rate-driven).
- Scenario = data + rules on a generic kernel; scripted solutions as
  acceptance tests.

## What the rebuild fixed

1. **One binding layer instead of three.** The prototype implemented
   affordances three times (hand-written providers, `Requirement.refine()`
   constraint solving, special-cased exits). WARREN action schemas declare
   **typed params** (`EntityParam`, `PlaceParam`, `ChoiceParam`, ...) that are
   the single source of truth for (a) validating submitted args, (b)
   enumerating available bindings for observations, and (c) generating LLM
   tool schemas.
2. **Perception is explicit.** A scenario declares a `PerceptionSpec`
   (sight radius in lattice/graph distance, which state fields are visible,
   minimap on/off). Observations are built from indexes, not whole-world
   scans. The text renderer is versioned and golden-tested because its wording
   is a scientific instrument.
3. **Processes instead of per-round rules.** World dynamics (fires, furnaces,
   NPC spawns) are scheduled on the sim-time event queue, so the same scenario
   behaves identically under different temporal policies. The prototype's
   `Rule`s fired per engine step, which coupled dynamics to the scheduler.
4. **Macro-movement.** `move_to(dest)` is a single durative action: the engine
   pathfinds, the runtime advances the agent hop-by-hop emitting progress
   events (which is also what makes sprites walk in the viewer). Agents do not
   burn an LLM inference per tile.
5. **Auto-derived loci.** Declarative effects report what they write; explicit
   `loci` are an override for contention modeling, not boilerplate.
6. **Delta-based traces.** A trace is genesis + events (with deltas) + wake
   records + periodic keyframes, not a world snapshot per frame. Replay,
   scoring, telemetry, and the viewer all read the same artifact.
7. **Top-down viewer.** Single self-contained HTML file, dependency-free
   vanilla JS/SVG. Tile-rendered spaces with emoji sprites declared in the
   scenario theme, pan/zoom, timeline scrub, movement tweens, inspector,
   follow-with-fog, message arcs. No hand-placed layout tables: grid spaces
   carry geometry; room spaces declare layout in the scenario.

## Layering

```
warren.core        kernel: world, components, delta, events, params, actions, engine
warren.runtime     sim clock, event queue, temporal policies, durative actions,
                   processes, messages, in-process coordinator, telemetry
warren.space       grid/room space compilers, pathfinding, range queries
warren.perception  visibility spec, observation builder, text renderer (versioned)
warren.mechanics   reusable packs: inventory, resources, comms, damage, vehicles,
                   production, encounters
warren.author      scenario micro-DSL + build-time validation
warren.agents      runners: scripted, random, policy NPCs, LLM adapter
warren.protocol    warren-agent/0 wire models (briefings, envelopes, commands)
warren.remote      mailbox + RemoteRunner for external agent clients
warren.client      httpx client + framework adapters for the remote protocol
warren.viz         trace writer + single-file HTML viewer + skin packs
warren.serve       FastAPI host: runs, spectators, /v1 control plane (optional extra)
scenarios/         bridge_repair, train_evacuation, pokemon_lite, factorio_lite,
                   overcooked_lite, saboteur_bridge, city_evacuation, forge
                   (+ skins/: per-scenario art packs)
```

Dependencies point downward only. The kernel knows nothing about spaces,
perception, or the runtime; packs are plain scenario-level code that happens to
ship with the library.

## Determinism contract

Given (genesis world, ordered action stream, seed), the world transition
system is deterministic. Scheduling policies change *which* actions get
proposed and when — histories differ across policies by design. Tests pin the
former, never the latter.

## Kernel data model

- `Entity(id, kind, template, name, components, state, tags)` — `components`
  is a dict of registered frozen dataclasses (typed config); `state` is the
  only mutable part.
- `Relation(src, kind, dst, props, state)`; the world indexes relations both
  ways, plus entities-by-kind, by-component, occupants-by-place.
- `Delta` ops: `set_state, inc_state, set_relation_state, add_rel, del_rel,
  spawn, despawn`. Worlds are only mutated via deltas; every delta is attached
  to an event in the append-only log.
- Places are entities (`kind="place"`). Grid cells are places generated by a
  `GridSpace` compiler and carry `(space, x, y, terrain)`; nothing else in the
  kernel privileges geometry.

## Observation / tool-call ergonomics

Affordances are grouped per action into one *parameterized tool* with
enumerated choices per param (capped), not one tool per binding. Free-form
params (message bodies, amounts) surface as schema fields. The observation
contains: identity/time block, place + minimap (grid worlds), visible entities
grouped by place, inventory, exits/moves, messages, goals, recent events, and
the tool list.
