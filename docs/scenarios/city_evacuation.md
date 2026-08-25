# city_evacuation — 100 agents, a river city, an information problem

> *A 32×24 Manhattan lattice split by a river. Trains appear at **random
> stations in random waves**; nobody sees farther than a block. Marshals
> broadcast arrivals on the dispatch net, civilians relay rumors by phone
> mid-walk, and two of the three bridges start buried under rubble that takes
> three people heaving together to clear.*

![City evacuation, mid-run](../media/city_evacuation.png)

The scale scenario: everything the engine claims — event-driven batching,
conservative contention, comms topology, group work — at 100 live agents on
768 cells.

## The world

- `GridSpace("metro")`, 32×24: avenue lattice (every 4th row/column), solid
  building blocks between, two parks, a 2-row river with bridges at
  x = 4, 16, 28.
- **Stations**: 8 POI intersections — six north of the river, **two south**,
  so most of the south bank has to cross.
- **Rubble** buries the west and center bridges (`weight: 3`). Routes through
  those cells start `open: false, blocked_by: rubble-N`. The east bridge is
  open — clearing rubble is a shortcut, not a requirement.
- **100 agents**: 82 civilians (60% carry phones, 3 contacts each),
  8 marshals (one per station, `Radio(channel="dispatch")`), 10 conductors
  (3 arrive with the first trains, 7 start at the depot).
- Trains: `Boardable(capacity, crew_skill="conduct")`, capacity 6–12,
  spawned by the `rail_service` process — every 25 s, 1–2 trains at *random*
  empty stations, each bringing back a waiting conductor from the depot.

## The information problem

Sight is 2 cells on a 32-cell-wide map: **nobody can see where the trains
are.** Knowledge moves in three hops:

1. A marshal sees a train arrive at their station and **radios** the dispatch
   net: `train@metro:12,4 seats=10`.
2. Marshals at other stations hear it and **say** it to the crowd waiting on
   their platform.
3. Civilians who learn it **call a phone contact while walking** — `call` is
   a voice-lane action, so the body keeps moving (this is the busy-lane
   system paying rent). Rumors age out of memory after 60 s.

Watch the events panel: the same fact ripples outward as radio → say → call
chains, and crowds visibly re-vector toward stations they cannot see.

## Group work: the rubble

`heave` is a durative action anyone beside the rubble can take. Each heave
stamps the actor into a **15-second sliding window** (hidden state); when 3
distinct agents land inside it, the rubble despawns and its routes reopen.
Public `heavers_now` state lets bystanders see a crew forming. Civilians who
need to cross detour to a nearby buried bridge, shout
`help clear the rubble at metro:4,11!`, and pitch in — but give up after a
few tries and take the long way if no crew forms.

## Goals

| id | condition | deadline |
|---|---|---|
| `first_wave` | 20 evacuated | — |
| `evacuate_all` | all 82 civilians | 600 s |

## Build parameters

```python
build_scenario(seed, n_civilians=82, n_conductors=10,
               phone_fraction=0.6, contacts_each=3)
```

## The solution crew

Civilians: board any train here with a seat; heave nearby rubble; chase the
freshest rumor (distance + staleness scored); otherwise wait at the nearest
station and listen. Marshals: announce local trains on the radio (re-announce
on seat-count changes), relay the net's freshest news out loud. Conductors:
exactly the `train_evacuation` shuttle — cab, boarding window, depart, depot,
return. Completes ~200-300 s depending on seed (seed 7: ~23 train services, ~470 says, ~106
radios, ~260 calls, and 3-person crews clearing both buried bridges).

## What it exercises

100-agent wake batches (≈27k wakes/run), pathfinding on a 768-cell lattice
with chokepoints, information propagation as a hard requirement, multi-agent
physical work with a sliding-window group counter, random supply against a
deadline, and viewer scale (34k-record traces load in ~4 s, scrubs ~56 ms).

## Things to try

- Jump the playhead to the first `heave` events and watch the crew form.
- Follow one civilian from rumor to platform (their observation shows the
  message that turned them around).
- `build_scenario(seed, phone_fraction=0.0)` — kill the phone tree and watch
  evacuation time stretch as information moves only marshal-to-platform.
- Raise `RUBBLE_WEIGHT` and see whether crews ever get big enough.
