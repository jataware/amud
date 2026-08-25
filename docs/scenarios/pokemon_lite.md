# pokemon_lite — linked overworld maps, wild ambushes, a gym to beat

> *Pallet Town, a wild Route 1 whose tall grass hides roaming creatures, and
> Pewter Gym where Brock waits. Battles are turn-based encounters: challenge,
> alternating strikes, knockout. Mission: Ash takes the badge.*

![Ash crossing Route 1](../media/pokemon_lite.gif)

The scenario that proves games with *sub-games* need no kernel support:
battles are ordinary entities plus three verbs from the encounters pack.

## The world

Three `GridSpace`s linked end to end — Pallet Town (with a Pokecenter),
Route 1 (tall grass, trees, a river bank), Pewter Gym:

| Terrain | Effect |
|---|---|
| `tall_grass` 🌿 | walkable, movement cost ×2 — and where the wilds lurk |
| `tree` 🌲 / `water` 🌊 | unwalkable; shape the route |
| `path` | fast lanes through town and grass |

Cast: **Ash** (`Combatant(attack=8, defense=3)`, 20 hp), **Misty**, **Brock**
(`attack=4, defense=4`, 16 hp), and three wild NPCs (a rattata, a pidgey, a
caterpie) with a shared ambush policy.

## Mechanics

From `encounters_pack()`:

- `challenge(target)` spawns a battle entity, marks both fighters
  `state.battle`, and gives the *challenged* party first strike.
- `strike(style ∈ fierce|guarded)` — fierce hits hard but risks a counter;
  guarded chips safely. Knockout despawns the battle, sets `fainted`,
  increments `wins`.
- `flee` — 50 % escape, failure costs the turn.
- Battles **pin their participants**: `move`/`move_to` require
  `not_in_battle`, and every walking hop re-checks it (`hop_guard`), so a
  wild creature that jumps you *mid-path* aborts your walk on the spot —
  visible in traces as `move_to aborted in_battle:battle-…`.

Scenario-local: `rest` at the Pokecenter restores full HP.

Battle IDs are `battle-<time>-<challenger>` — deterministic, and readable in
the event feed.

![Turn-based battle at the gym, inspector on Ash](../media/pokemon_battle.png)

## Goal

`badge` — Brock is fainted (deadline 600 s). Solution crew completes in
~26 s across every tested seed; wild ambushes en route change the path but
not the outcome.

## What it exercises

Multiple linked spaces, terrain costs, NPC populations with policy runners,
turn-based sub-encounters gating movement, per-hop plan guards, per-entity
sprite theming.

## Things to try

- Seed 2 routes Ash through occupied grass — watch the ambush interrupt his
  walk, the fight, and the resumed journey.
- Hand Ash to Claude: `python examples/llm_agents.py pokemon_lite --agents ash`.
  The battle tools only surface on his turn, so the model can't strike out of
  turn even if it tries.
- Nerf Ash back to `attack=6, hp=14` and watch him lose to guarded Brock —
  then teach the runner to `rest` and rematch.
