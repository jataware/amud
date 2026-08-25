# bridge_repair — disaster response on a room graph

> *A storm knocked out the bridge to the north clinic. The engineer must fetch
> the toolbox and repair the bridge; the medic must carry medkits from the
> shelter cache to the clinic ward — unreachable until the bridge reopens.
> Radios coordinate across the map.*

![Mid-run: the engineer repairing at Bridge Deck, inspector open](../media/bridge_repair.png)

The direct descendant of the original AMUD bridge scenario, and the DSL's
litmus test: the whole world is ~120 lines in
[`scenarios/bridge_repair.py`](../../scenarios/bridge_repair.py).

## The world

Seven named rooms (a `RoomSpace` — the classic MUD shape, no grid):

```
Repair Camp ─ Crossroads ─ South Bank ─ Bridge Deck ═╪═ North Bank ─ North Clinic
   Shelter ──────┘                       (blocked until integrity ≥ 2)
```

| Who / what | Where | Notes |
|---|---|---|
| Sam the engineer | Repair Camp | `repair.mechanical` skill, radio |
| Val the medic | Shelter | radio |
| Rae the coordinator | Crossroads | radio |
| heavy toolbox | Repair Camp | `RepairTool(power=1, skill="repair.mechanical")` |
| medkit cache | Shelter | `Stockpile`, 2 medkits |
| clinic ward | North Clinic | `Stockpile` — the delivery target |
| the river bridge | Bridge Deck | `Damageable` 0/2 + `Blocks` on the deck↔north-bank route, `min=2` |

## Mechanics

Packs: inventory (`take/drop/give`), resources (`collect/deposit` medkits),
comms (`say` + `radio` on the shared `rescue-net` channel), damage
(`repair`), plus `move_to`. No scenario-local verbs at all — the bridge *is*
the damage pack configured with a blocker.

Route openness is relation state maintained by the blocker: pathfinding,
`move_to` validation, exits in observations, and the viewer all read the same
fact, which is why the medic's early `move_to north_clinic` rejects with
`dest:unreachable:north_clinic`.

## Goals

| id | condition | deadline | public |
|---|---|---|---|
| `repair_bridge` | bridge integrity ≥ 2 | 120 s | hidden |
| `open_passage` | deck↔north-bank route open | 140 s | hidden |
| `deliver_medkits` | clinic ward holds 2 medkits | 240 s | **shown to agents** |

Agents only see the delivery goal — discovering that the bridge is the
obstacle is part of the task.

## The solution crew (`solution_runners()`)

Engineer: take toolbox → walk to deck → repair ×2 → **radio "road is open"**.
Medic: collect medkits → walk to South Bank → *wait for the radio call* →
cross → deposit. The medic's trigger is the message, not polling — the demo
trace shows the radio arc landing and the medic moving ~2 s later.
Completes at t≈23 s, score 1.00.

## What it exercises

Blocked-route dynamics, radio latency as a coordination constraint,
`Stockpile` logistics, hidden vs public goals, rejection reasons as agent
feedback.

## Things to try

- `perception=PerceptionSpec(sight=0)` is the default — agents are blind
  beyond their room. Give them the radio or nothing.
- Raise `radio` latency in `RuntimeConfig` and watch the medic depart late.
- Run the LLM crew: `python examples/llm_agents.py bridge_repair` — the
  observation text carries everything needed to solve it cold.
- The saboteur variant of this map: [saboteur_bridge](saboteur_bridge.md).
