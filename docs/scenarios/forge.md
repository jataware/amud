# forge — a six-zone war economy

> *Miners fill depots on the ridge and the contested frontier; truck convoys
> haul ore, coal, and sulfur down to Forgeton's smelters and plants;
> a second leg carries plates, parts, and charges to Port Azure, where the
> assembly hall builds interceptors and export officers load them onto
> scheduled ships. Raiders siphon parked trucks, mug couriers, and drop the
> bridges. Militia patrol, engineers repair, dispatchers narrate depot
> levels on the radio. Nobody sees more than three tiles.*
>
> **[▶ watch it in your browser](https://www.jataware.com/demos/amud/forge.html)**

![The six-zone theater at full tempo](../media/forge.gif)

The flagship scenario: the largest world, the deepest dependency chain, and
the most role types ([`scenarios/forge.py`](../../scenarios/forge.py)).

## The world

Six grid zones, route-linked at gate cells — one connected world, not
instanced maps:

```
   frontier (rich ore + sulfur · raider hollow · militia outpost)
       │ mountain pass
   ridge (ore + coal · mining camp) ══ crossroads (two bridges · roadhouse) ══ forgeton (smelters · plants)
                                          ║                                       ║ highway
                                       pinewood (sulfur pits)                  port (assembly · export dock)
```

The crossroads' creek is spanned by two sabotage-able bridges (`Damageable` +
`Blocks`); the frontier is where the ore is richest and the militia thinnest.

## The economy

A three-tier production chain over `production_pack` auto-producers:

| Recipe | At | In → out |
|---|---|---|
| smelt | smelter ×2 | 2 iron_ore + 1 coal → 1 iron_plate |
| synthesize | chem plant | 2 sulfur + 1 coal → 2 chemicals |
| machine | parts plant | 2 iron_plate → 1 mech_parts |
| fill | munitions plant | 1 iron_plate + 2 chemicals → 1 charge |
| assemble | assembly hall | 3 mech_parts + 2 charge + 1 iron_plate → 1 interceptor |

An `export_ship` process calls at the dock every 75 s and takes every
interceptor in the dock depot. Six trucks (`Boardable` with a `drive`-skilled
cab + a 60-unit `Stockpile`) run the long legs via the scenario's `drive_to`
verb — the truck pathfinds and rolls with driver and cargo aboard.

## The population (~90)

| Role | n | Does |
|---|---|---|
| miners | 24 | work a home vein, walk full loads to the nearest depot |
| haulers | 12 | load trucks, drive fixed legs, unload |
| operators + porters | 18 | shuttle inputs depot → plant and products back |
| militia + guards | 12 | patrol, challenge raiders (`encounters_pack` battles), confiscate loot |
| engineers | 4 | walk a bridge circuit, `repair` sabotage damage |
| dispatchers | 4 | radio depot stock levels on the dispatch net |
| export officers | 2 | carry interceptors from assembly to the dock |
| **raiders** (NPCs) | 12 | rob downed couriers, siphon unattended trucks, `sabotage` bridges, bank loot at their hollow |

Knocked-out agents recover after a minute and walk home — combat is
attrition and delay, not permadeath.

## Goals

- `first_shipment` — ship one interceptor.
- `quota` — deliver 8 interceptors (deadline 900 s).

`build_scenario(seed, quota=8, deadline_ms=900_000, n_raiders=12)`.

## The solution crew

Nine scripted role policies run the whole economy end to end and make the
quota with ~25% of the deadline to spare. The interesting failures are
logistical, not scripted: watch the timeline for the stretch where the
smelters starve because every hauler is mid-leg — a supply-chain stall that
emerges from purely local decisions.

## What it exercises

Multi-zone worlds with chokepoints, a five-recipe dependency chain, crewed
cargo vehicles, open-world combat with looting, infrastructure
sabotage/repair feeding back into pathfinding, radio information flow, and
~90 heterogeneous roles — at event-driven scale (the same world shape is the
scale benchmark in [`examples/bench_scale.py`](../../examples/bench_scale.py)).

## Things to try

- `n_raiders=24` — double the interdiction pressure and watch which leg of
  the chain collapses first.
- Sabotage economics: seed a run where raiders get the bridges early; the
  engineers' repair circuit becomes the binding constraint on everything.
- `python examples/record_swarm_demo.py 1000 90` — the same world shape at
  1,000 agents ([hosted demo](https://www.jataware.com/demos/amud/swarm_1000.html)).
