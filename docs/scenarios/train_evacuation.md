# train_evacuation — a crowd, four platforms, not enough seats

> *People scatter across a 10×10 street grid; capacity-limited trains wait at
> the corner stations. Anyone can board a seat; a conductor boards the cab,
> flipping the train's public `crewed` flag — the signal it can depart.
> Departing evacuates everyone in the seats, and the crew leave **with** the
> train: they ride to the off-map depot and come back with the next service.*

![90 seconds of evacuation](../media/train_evacuation.gif)

The population scenario: the one to open first, and the stress case for
capacity contention and macro-movement.

## The world

- `GridSpace("city")`, 10×10 streets; the four corners are POI "stations".
- **40 people** (default), 4 of them conductors (`conduct` skill, ✈️ glyph).
- **Trains**: `Boardable(capacity=9, crew_skill="conduct")`, spawned at each
  corner at t=0 and re-spawned at empty platforms every 40 s by the
  `rail_line` process — which also drops returning conductors at platforms
  that need crew. **Seat parity**: 4×9 = 36 seats for 36 passengers (plus 4
  cabs for 4 conductors — 40 people, 40 spots), so a crowd bunching at one
  corner guarantees someone gets bounced.
- Half the people carry phones with 3 random contacts each (`call` is
  point-to-point with radio-class latency — rumor topology, not broadcast).
- A `scoreboard` meta entity tracks `evacuated / total`.

## Mechanics

- `board` contends on the train's `onboard` counter — 15 people rushing a
  9-seat train admit exactly 9, the rest get `full`. A conductor boards the
  **cab** instead (no seat consumed) and sets `crewed: true`, visible to
  everyone whose sight reaches the train.
- `depart` (scenario-local, conductor-only): passengers despawn and count as
  evacuated; **the crew leave with the train** — they land at the `depot`
  place and the rail line redeploys them with the next spawn.
- Movement and boarding require being on foot — nobody "walks off" a moving
  count (this rule exists because chaos testing broke the counter without it).

## Goals

| id | condition | deadline |
|---|---|---|
| `first_wave` | 10 evacuated | — |
| `evacuate_all` | all 36 passengers evacuated (conductors are staff) | 600 s |

## Build parameters

```python
build_scenario(seed, n_people=40, n_conductors=4, capacity=9,
               phone_fraction=0.5, contacts_each=3)
```

## The solution crew

Citizens: walk to the nearest corner, board if there's room, re-route to
another corner when full, nap between trains. Conductors: claim an uncrewed
cab (seeking the next corner if it's taken), give each train a 20 s boarding
window, then depart — riding out with the train and returning with the next
one. Completes in ~70–78 s with 5–7 train services.

## What it exercises

Contention at scale, `move_to` macro-movement (one decision → up to 18 hops),
despawn as a game mechanic, sim-clock processes (the rail line), vehicles as
containers (riders vanish from the map into an occupancy badge), point-to-point
comms, and 40-agent wake batching.

## Things to try

- **Follow a conductor** in the viewer (fog-of-war shows how little any one
  agent sees of the crowd):
  ![Follow mode](../media/train_evacuation_follow.png)
- Squeeze it: `build_scenario(seed, n_people=60, capacity=6)` — watch the
  full-train re-routing become the dominant behavior.
- Watch a train's `crewed` flag flip in the inspector when its conductor
  climbs into the cab.
- `--pace 4` on the live server makes this the best spectator demo.
- Chaos version: attach `RandomRunner`s (see `tests/test_hardening.py`) —
  the invariants hold even when everyone acts randomly.
