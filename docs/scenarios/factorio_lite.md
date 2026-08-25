# factorio_lite — the factory must grow

> *A frontier grid with iron, coal, and stone deposits. Engineers gather raw
> resources, build furnaces and assemblers, and keep them fed. The machines
> run themselves — the game is logistics, not button-mashing.*

![The base at t=45s: furnace built and smelting, both engineers hauling](../media/factorio.png)

The production-chain scenario: recipes as data, machines as processes.

## The world

A 10×8 `GridSpace` with rock outcrops; POIs: **the base pad** (concrete),
**iron ridge**, **coal seam**, **stone quarry** — each with a `ResourceNode`
(iron 40, coal 40, stone 30; 2–3 units per gather). Two engineers, **Red**
and **Blu**, start at the base.

## Mechanics

All configuration of `production_pack` — no scenario-local verbs:

```
gather   ore/coal/stone from a node you're standing on
craft    gear            = 1 iron_plate            (in your hands)
build    furnace         = 3 stone                 (placed where you stand)
         assembler       = 2 iron_plate + 1 gear
deposit/collect          move resources between you and any machine
```

Machines carry `Producer` + `Stockpile` components and convert
**automatically** every 3 s while supplied (`auto_produce` process):

```
furnace    1 iron_ore + 1 coal (fuel)  →  1 iron_plate
assembler  1 iron_plate + 1 gear       →  1 circuit
```

The acceptance test asserts the point: **zero** manual `produce` actions in
the whole run; every conversion is a `process:auto_produce` system event.

Built fixtures get sequential ids (`furnace-1`, `assembler-1`) and appear in
the viewer the moment the build completes.

## Goals

| id | condition | deadline |
|---|---|---|
| `first_furnace` | `furnace-1` exists | — |
| `circuits` | assembler holds ≥ 2 circuits | 900 s |

`build_scenario(seed, circuits_needed=2)`.

## The solution crew

A two-role division of labor: **Red** bootstraps (stone → furnace → 8 coal +
8 ore → feed the furnace), **Blu** waits at base watching the furnace's plate
count, then collects 7 plates → crafts 3 gears → builds the assembler →
feeds it. Circuits appear on the auto ticks; done at t=60 s.

## What it exercises

World-modifying actions (spawning fixtures), recipe systems as pack
configuration, sim-clock production (identical under any wake policy),
`Stockpile` capacity/acceptance rules, two-agent dependency chains
(Blu's plan blocks on Red's furnace output).

## Things to try

- Watch `furnace-1` in the viewer inspector — its state sparks with each auto
  tick: ore down, plates up.
- Starve it: drop `coal-node` to `{"coal": 4}` and watch the chain stall with
  honest `missing:coal:need_1` rejections when Blu tries to over-craft.
- Add a second furnace to the crew's plan — the pack already supports any
  number; only the runner scripts are single-furnace.
- Scale the map: the ASCII rows are the entire map definition.
