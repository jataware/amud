# Scenario catalog

Eight scenarios ship with WARREN. Each is a self-contained file in
[`scenarios/`](../../scenarios), each completes its mission under its
`solution_runners()` crew (that's its acceptance test), and each was chosen
to exercise a different slice of the engine:

| Scenario | World shape | Population | Distinctive mechanics | Doc |
|---|---|---|---|---|
| [bridge_repair](bridge_repair.md) | 7-room graph | 3 | blocked routes, radio coordination, hidden goals | ~2 min |
| [train_evacuation](train_evacuation.md) | 10×10 grid | 40 + trains | capacity contention, despawn-as-goal, respawning vehicles, phone contacts | ~73 s |
| [pokemon_lite](pokemon_lite.md) | 3 linked grids | 3 + 3 NPCs | turn-based battles, wild ambushes that interrupt walks, terrain cost | ~26 s |
| [factorio_lite](factorio_lite.md) | 10×8 grid | 2 | building fixtures, recipes, auto-producing machines | ~60 s |
| [overcooked_lite](overcooked_lite.md) | 7×5 kitchen | 2 | multi-stage pipeline, order pressure, tight-space coordination | ~73 s |
| [saboteur_bridge](saboteur_bridge.md) | 4-room graph | 4 (1 hidden adversary) | hidden roles, witness-dependent events, re-observation | ~18 s |
| [city_evacuation](city_evacuation.md) | 32×24 river city | **100** + trains | rumor propagation, random supply, 3-person rubble clearing, crewed shuttles | ~346 s |
| [forge](forge.md) | **6 linked zones** | **~90** incl. 12 raider NPCs | three-tier production chain, driveable cargo trucks, combat + looting, bridge sabotage/repair, radio dispatch | ~11 min |

All eight run from one command:

```bash
uv run python examples/record_demos.py     # traces + viewer HTML into runs/
```

Reading order if you want to write your own: **overcooked_lite** (smallest
complete example) → **bridge_repair** (packs + blockers) →
**saboteur_bridge** (information design) → the [authoring guide](../authoring.md).
