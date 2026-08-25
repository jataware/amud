# Authoring WARREN scenarios

This is the guide a human — or a coding agent — reads to write a new scenario.
A scenario file exposes one function:

```python
def build_scenario(seed: int = 0, **params) -> Scenario: ...
```

and optionally `solution_runners()` returning a known-good crew for tests and
demos. Look at `scenarios/overcooked_lite.py` for the smallest complete
example, `scenarios/saboteur_bridge.py` for hidden information, and
`scenarios/factorio_lite.py` for production chains.

## 1. Spaces: where things happen

Grids are ASCII art; rooms are named nodes with map coordinates (the viewer
uses them, nothing else does).

```python
from warren.space import GridSpace, Room, RoomSpace, Terrain, link

s.space(GridSpace("meadow", rows=[
    "TT....",
    "T..~~.",
    "......",
], legend={
    ".": Terrain("grass"),
    "T": Terrain("tree", walkable=False),
    "~": Terrain("water", walkable=False),
}))
s.space(RoomSpace("camp", rooms=(Room("tent", (0, 0), name="The Tent"),), edges=()))
link(s.world, "tent", "meadow:0,2")   # connect spaces
```

Cells are places named `space:x,y`. Tag important ones as points of interest —
they become `move_to` choices in observations:

```python
s.world.get("meadow:5,2").tags = frozenset({"poi"})
s.world.get("meadow:5,2").name = "the old ford"
```

Terrain `cost` multiplies movement time; unwalkable terrain gets no routes.
Route openness is relation state (`open`, `blocked_by`) — the damage pack's
`Blocks` component maintains it for you.

## 2. Entities

```python
s.agent("scout-1", template="scout", name="Robin", at="meadow:0,2",
        skills=["tracking"],            # becomes tag skill:tracking
        holds=["horn-1"],               # inventory at start
        state={"hp": 10, "_role": "loyal"})   # "_" prefix: never observable
s.item("horn-1", name="brass horn", components=[Carryable()])
s.fixture("shrine", at="meadow:3,0", desc="Weathered stone, faintly warm.")
s.agent("wolf-1", npc=True, ...)        # NPCs: same engine, cheaper runners
```

Components are frozen dataclasses registered with `@component("name")`.
Define scenario-local ones freely — the kernel indexes them and params can
target them:

```python
from warren.core import component

@component("beacon")
class Beacon:
    range_cells: int = 4
```

## 3. Mechanics: packs first, then your own verbs

```python
s.use(
    inventory_pack(),                       # take / drop / give
    resources_pack(["water", "ore"]),       # collect / deposit over stockpiles
    comms_pack(say=True, radio=True),       # local speech + channel radio
    damage_pack(),                          # repair + route blockers
    vehicles_pack(),                        # board / disembark with capacity
    production_pack(craft=[...], build=[...], produce=[...]),
    encounters_pack(),                      # turn-based battles
)
s.action(move_to_action(hop_ms=Duration(600, 900)))
```

A custom verb is an `ActionSchema`. **Typed params are the whole trick** —
one declaration drives validation, the choices agents see, and the LLM tool
schema:

```python
from warren.core import ActionSchema, Delta, Duration, EntityParam, Fx, StateGte

def light_beacon() -> ActionSchema:
    def do_light(ctx):
        return Delta(set_state=((ctx.ref("$beacon"), "lit", True),))

    return ActionSchema(
        name="light_beacon",
        params={"beacon": EntityParam(comp="beacon", scope="colocated",
                                      doc="An unlit beacon here.")},
        require=[StateGte("actor", "torches", 1)],
        effects=[Fx(do_light, at=lambda ctx: {("state", ctx.ref("$beacon"), "lit")})],
        duration=Duration(1_500, 2_000),
        describe="Light {beacon}.",
    )
```

Guidelines that keep scenarios honest:

- **Rejection reasons are agent-facing prose.** `insufficient:torches:0<1`
  teaches; `error` doesn't. The built-in predicates already do this.
- **Declarative effects derive write-loci automatically**; give `Fx` explicit
  loci so contention detection stays sound.
- **Contention is free.** Capacity limits, single-owner items, and depleting
  stockpiles all resolve correctly because contending actions re-validate
  sequentially. Add a `resolver=Contest(score=...)` only for exclusive wins.
- **Durative work**: pass `duration=` for a delayed single effect, or
  `plan=` for multi-step execution with per-step guards (see
  `warren/space/move.py` for the canonical example).

## 4. World dynamics: processes

Anything that happens on the clock rather than by an agent's hand:

```python
from warren.runtime import Process

def spread_fire(world, time, rng):
    ...
    return [Delta(...)]          # or a list of Actions for NPC-ish behavior

s.process(Process("fire", every_ms=5_000, fn=spread_fire))
```

Processes run identically under every wake policy — never encode dynamics in
runners or rules-per-round.

## 5. Goals, perception, presentation

```python
s.goal("signal", state_at_least("beacon-1", "lit", 1), "Light the beacon.",
       deadline_ms=300_000, public=True)

s.perception(PerceptionSpec(sight=2, minimap=True, minimap_radius=3,
                            hide_state=("hp",)))   # plus "_" prefix always hidden

s.theme({
    "template:scout": Glyph("🏹", "s", "#e8c468"),   # sprite, minimap char, color
    "terrain:grass":  Glyph("", ".", "#1e3323"),
})
s.policy(EventDriven(heartbeat_ms=4_000))
s.config(RuntimeConfig(latencies={"local": Duration(200, 500)}))
```

Observation text is versioned (`warren.perception.OBS_VERSION`) and pinned by
golden tests — it is the scientific instrument agents read. If you change the
renderer, bump the version and expect eval results to shift.

### Skin packs: game-quality art per scenario

The theme gives every scenario a workable look for free. To take one scenario
to real-video-game quality, attach a **skin pack** — a data-only directory of
sprite sheets plus a `skin.toml` manifest that maps the *same theme keys*
(`terrain:...`, `template:...`, `id:...`, `kind:...`) to tiles and animated
sprites:

```python
s.skin("overcooked_lite")        # resolves to scenarios/skins/overcooked_lite/
```

The pack ref rides in the trace header; `export_html` inlines the sheets into
the single-file viewer. Packs support animated characters (4-direction
idle/walk cycles driven by movement facing), terrain variants (hash or
checker patterns), and multi-tile station sprites — see
`scenarios/skins/overcooked_lite/` for a complete worked example and
`warren/viz/skin.py` for the manifest format. Coverage is always partial-safe:
any key the pack misses falls back to the global pixel skin, then the emoji
theme. Simulation, observations, and scoring never see any of it.

## 6. Runners and tests

Every scenario ships an acceptance test driving `solution_runners()` to
mission completion, plus targeted tests for its distinctive mechanic:

```python
def test_solution_completes():
    scenario = build_scenario()
    sim = scenario.simulation(seed=3, runners=solution_runners())
    assert sim.run(until_ms=300_000) == "completed"
```

A built `Scenario` is a **run factory**: every `simulation()` call clones the
genesis world, so runs never bleed into each other. Read post-run state from
`sim.world` — `scenario.world` stays pristine.

Runner rules of thumb:

- `PolicyRunner(fn)` for state-machine crews and NPCs; `ScriptedRunner` for
  fixed plans; `RandomRunner` as a chaos monkey; async callables for LLMs.
- **Determinism**: never use Python's `hash()` in a policy (it's randomized
  per process) — use `zlib.crc32`. All engine randomness derives from the seed.
- Rejected actions re-wake the agent after `rejection_ms`; busy-lane
  rejections re-wake when the lane frees. Don't build tight retry loops.
- **Check `obs.busy` first.** An agent mid-walk can be woken early (a message
  arrives, something happens nearby). Its body lane is still occupied:
  `obs.busy` lists what it's doing and until when, `obs.tools` already
  excludes busy-lane actions, and the text observation says
  `You are busy: move_to (dest=...)`. The idiom:

  ```python
  def medic(obs, mem):
      if any("open" in str(m.get("body", "")) for m in obs.messages):
          mem["bridge_open"] = True     # remember the message *before* the guard —
      if obs.busy:                      # inboxes are consumed at observation time
          return None                   # keep walking; decide again when free
      ...
  ```

  Voice-lane actions (`say`, `radio`) stay available mid-walk, so a policy
  that wants to reply on the move still can.

## 7. Record it

```python
# add to DEMOS in examples/record_demos.py, then:
python examples/record_demos.py my_scenario   # -> runs/my_scenario.html
```

If the trace looks wrong in the viewer, the scenario is wrong — the viewer
renders exactly what the event log says happened.
