"""City evacuation: 100 agents, a river city, and an information problem.

A 32×24 city — Manhattan street lattice, building blocks, two parks, a river
crossed by three bridges — must be evacuated by trains that appear at
**random stations in random waves**. Nobody can see far (sight 2 on a map
this size), so the scenario is really about *information*:

- **Marshals** (one per station, radios on the dispatch net) broadcast train
  arrivals and seat counts to each other, and relay the freshest news out
  loud to the crowd waiting at their station.
- **Civilians** carry phones: when they learn where seats are, they call a
  contact — usually *while walking* (calls are voice-lane, the body keeps
  moving). Rumor topology, not global knowledge.
- **Conductors** shuttle exactly as in ``train_evacuation``: cab in, depart,
  depot, back with the next service.

Two of the three bridges start buried under rubble that takes **three people
heaving within a 15-second window** to clear — a multi-agent obstacle on the
busiest chokepoints. Clearing them is optional (the east bridge is open) but
shortens the south bank's commute enormously.

Exercises: 100-agent wake batching, a large lattice with chokepoints,
information propagation as a hard requirement, group physical work, random
supply against a deadline.
"""
from __future__ import annotations

import random
import zlib


def _stable_hash(s: str) -> int:
    return zlib.crc32(s.encode())


from warren.author import Scenario, ScenarioDef
from warren.core import (
    ActionSchema,
    Delta,
    Duration,
    EntityParam,
    Fx,
    HasSkill,
    StateFalsy,
)
from warren.core.ctx import Check, OK
from warren.core.predicates import Aboard
from warren.mechanics import Boardable, Carryable, Phone, Radio, comms_pack, vehicles_pack
from warren.perception import Glyph, PerceptionSpec
from warren.runtime import Act, EventDriven, Process, RuntimeConfig, Sleep
from warren.runtime.goals import state_at_least
from warren.space import GridSpace, Terrain, move_to_action
from warren.agents import PolicyRunner

W, H = 32, 24
RIVER_ROWS = (11, 12)
BRIDGE_COLS = (4, 16, 28)          # west, center, east
RUBBLE_BRIDGES = (4, 16)           # west + center start buried; east is open
HEAVE_WINDOW_MS = 15_000
RUBBLE_WEIGHT = 3

STREET = Terrain("street")
STATION = Terrain("station")
BRIDGE = Terrain("bridge")
PARK = Terrain("park", cost=2)
RIVER = Terrain("river", walkable=False)
BUILDING = Terrain("building", walkable=False)

# station intersections (all on the avenue lattice) — six north of the
# river, two south: most of the south bank has to cross to get out
STATION_XY = [(4, 0), (12, 4), (20, 0), (28, 4), (8, 8), (24, 8),
              (12, 20), (28, 16)]
STATION_CELLS = [f"metro:{x},{y}" for x, y in STATION_XY]


def _city_rows() -> list[str]:
    grid = [["#"] * W for _ in range(H)]
    for y in range(H):
        for x in range(W):
            if x % 4 == 0 or y % 4 == 0:
                grid[y][x] = "."         # avenue lattice
    for y in RIVER_ROWS:                 # the river severs the lattice...
        for x in range(W):
            grid[y][x] = "~"
        for x in BRIDGE_COLS:            # ...except at the bridges
            grid[y][x] = "="
    for px, py in ((9, 1), (21, 17)):    # two park blocks
        for y in range(py, py + 3):
            for x in range(px, px + 3):
                grid[y][x] = ","
    for x, y in STATION_XY:
        grid[y][x] = "S"
    return ["".join(row) for row in grid]


def _xy(cell: str) -> tuple[int, int]:
    x, y = cell.split(":")[1].split(",")
    return int(x), int(y)


def _dist(a: str, b: str) -> int:
    ax, ay = _xy(a)
    bx, by = _xy(b)
    return abs(ax - bx) + abs(ay - by)


# ------------------------------------------------------------------ actions
def depart_action() -> ActionSchema:
    """As in train_evacuation: seats evacuate, crew ride out to the depot."""

    def do_depart(ctx):
        from warren.core import Relation

        train = ctx.entity("$train")
        aboard = [e for e in ctx.world.occupants(train.id) if e.kind == "agent"]
        # crew is whoever holds the conducting skill (as in train_evacuation);
        # every other passenger — civilian or staff — evacuates as a rider
        crew = [e.id for e in aboard if e.has_tag("skill:conduct")]
        riders = [e.id for e in aboard if not e.has_tag("skill:conduct")]
        # riders take their belongings with them: a held item left behind
        # would survive as a permanently unplaced orphan
        held = [item.id for rider in riders for item in ctx.world.held_by(rider)]
        return Delta(
            set_state=((train.id, "departed", True),),
            despawn=(*riders, *held, train.id),
            add_rel=tuple(Relation(member, "at", "depot") for member in crew),
            inc_state=(("scoreboard", "evacuated", len(riders)),),
        )

    return ActionSchema(
        name="depart",
        params={"train": EntityParam(comp="boardable", scope="world",
                                     doc="The train you are aboard.")},
        require=[Aboard("$train"), HasSkill("conduct"), StateFalsy("$train", "departed")],
        effects=[Fx(do_depart, at=lambda ctx: {
            ("state", ctx.ref("$train"), "onboard"),
            ("state", ctx.ref("$train"), "departed"),
        })],
        duration=Duration(4_000, 5_000),
        describe="Drive this train out of the city with everyone aboard. "
                 "You leave with it and return with the next service.",
    )


def heave_action() -> ActionSchema:
    """Group work: rubble clears when ``weight`` distinct agents heave within
    the window. Progress is public state (``heavers_now``) so bystanders can
    see a crew forming."""

    def near_rubble(ctx):
        rubble = ctx.entity("$rubble")
        rubble_at = ctx.world.place_of(rubble.id)
        here = ctx.world.place_of(ctx.actor)
        if here == rubble_at or (
                here and rubble_at
                and ctx.world.relation(here, "route", rubble_at) is not None):
            return OK
        return Check(False, "not_beside_rubble")

    def do_heave(ctx):
        rubble = ctx.entity("$rubble")
        now = ctx.time
        recent = [pair for pair in rubble.state.get("_heavers", ())
                  if now - pair[1] <= HEAVE_WINDOW_MS and pair[0] != ctx.actor]
        recent = [*recent, [ctx.actor, now]]
        crew = {pair[0] for pair in recent}
        if len(crew) < rubble.state["weight"]:
            return Delta(set_state=((rubble.id, "_heavers", recent),
                                    (rubble.id, "heavers_now", len(crew))))
        cell = ctx.world.place_of(rubble.id)
        updates = []
        for route in ctx.world.adjacent_places(cell, only_open=False):
            updates += [(cell, "route", route.dst, "open", True),
                        (cell, "route", route.dst, "blocked_by", ""),
                        (route.dst, "route", cell, "open", True),
                        (route.dst, "route", cell, "blocked_by", "")]
        return Delta(despawn=(rubble.id,), set_relation_state=tuple(updates))

    return ActionSchema(
        name="heave",
        params={"rubble": EntityParam(kind="fixture", scope="world",
                                      where=lambda ctx, e: e.template == "rubble",
                                      doc="Rubble within reach.")},
        require=[near_rubble],
        effects=[Fx(do_heave, at=lambda ctx: {("state", ctx.ref("$rubble"), "_heavers")})],
        duration=Duration(1_600, 2_400),
        describe="Throw your weight at {rubble} — it takes several people together.",
    )


# -------------------------------------------------------------------- build
def build_scenario(seed: int = 0, *, n_civilians: int = 82, n_conductors: int = 10,
                   phone_fraction: float = 0.6, contacts_each: int = 3) -> Scenario:
    rng = random.Random(seed)
    s = ScenarioDef("city_evacuation",
                    desc="100 people, a river city, trains at random stations — "
                         "and nobody can see farther than a block.")
    rows = _city_rows()
    s.space(GridSpace("metro", rows=rows,
                      legend={".": STREET, "S": STATION, "=": BRIDGE,
                              ",": PARK, "~": RIVER, "#": BUILDING}))
    s.entity("depot", "place", name="rail depot",
             desc="Off-map staging where departed trains and their crews turn around.")

    for index, cell in enumerate(STATION_CELLS):
        s.world.get(cell).tags = frozenset({"poi"})
        s.world.get(cell).name = f"station {index + 1}"

    # rubble on the west + center bridges: sever the crossing at the north cell
    for rubble_index, x in enumerate(RUBBLE_BRIDGES):
        cell = f"metro:{x},{RIVER_ROWS[0]}"
        rubble_id = f"rubble-{rubble_index + 1}"
        s.entity(rubble_id, "fixture", template="rubble", name="rubble pile",
                 desc="Collapsed masonry across the bridge. Too heavy for one person.",
                 state={"weight": RUBBLE_WEIGHT, "heavers_now": 0, "_heavers": []},
                 at=cell)
        for route in s.world.adjacent_places(cell, only_open=False):
            for src, dst in ((cell, route.dst), (route.dst, cell)):
                rel = s.world.relation(src, "route", dst)
                if rel is not None:
                    rel.state["open"] = False
                    rel.state["blocked_by"] = rubble_id

    walkable = [f"metro:{x},{y}" for y in range(H) for x in range(W)
                if rows[y][x] in ".,S"]

    # --- trains: three initial services at random stations
    first_stations = rng.sample(STATION_CELLS, 3)
    for index, cell in enumerate(first_stations):
        capacity = rng.choice([6, 8, 10])
        s.vehicle(f"train-{index + 1}", template="train", name=f"Train {index + 1}",
                  at=cell, components=[Boardable(capacity, crew_skill="conduct")],
                  state={"onboard": 0, "capacity": capacity,
                         "crewed": False, "departed": False})

    # --- people: civilians everywhere, a marshal at every station,
    #     three conductors with the first trains and the rest at the depot
    civilians = [f"c{index + 1:03d}" for index in range(n_civilians)]
    for person in civilians:
        s.agent(person, template="civilian", name=person, at=rng.choice(walkable))
    for index, cell in enumerate(STATION_CELLS):
        s.agent(f"marshal-{index + 1}", template="marshal",
                name=f"marshal {index + 1}", at=cell,
                components=[Radio(channel="dispatch")], tags=["staff"])
    for index in range(n_conductors):
        at = first_stations[index] if index < len(first_stations) else "depot"
        s.agent(f"conductor-{index + 1}", template="conductor",
                name=f"conductor {index + 1}", skills=["conduct"], at=at,
                components=[Radio(channel="dispatch")], tags=["staff"])

    for person in civilians:
        if rng.random() < phone_fraction:
            phone_id = f"phone-{person}"
            s.item(phone_id, template="phone", name="phone",
                   components=[Carryable(), Phone()])
            s.relation(person, "holds", phone_id)
            others = [p for p in civilians if p != person]
            for contact in rng.sample(others, min(contacts_each, len(others))):
                s.relation(person, "contact", contact)

    s.entity("scoreboard", "meta",
             state={"evacuated": 0, "total": n_civilians,
                    "trains_spawned": len(first_stations)})

    s.use(vehicles_pack(board_ms=Duration(600, 950)),
          comms_pack(say=True, radio=True, phone=True))
    s.action(move_to_action(hop_ms=Duration(700, 1_200)))
    s.action(depart_action())
    s.action(heave_action())

    # --- the rail service: every 25 s a random wave of trains at random
    #     empty stations; waiting conductors ride back in with them
    def rail_service(world, time, wave_rng):
        from warren.core import Entity, Relation

        board = world.get("scoreboard")
        spawned = board.state["trains_spawned"]
        waiting = sorted(e.id for e in world.occupants("depot") if e.kind == "agent")
        empty = []
        deltas = []
        for cell in STATION_CELLS:
            parked = next((e for e in world.occupants(cell) if e.has("boardable")), None)
            if parked is None:
                empty.append(cell)
            elif (waiting and not parked.state.get("crewed")
                    and not parked.state.get("departed")):
                who = waiting.pop(0)
                deltas.append(Delta(del_rel=((who, "at", "depot"),),
                                    add_rel=(Relation(who, "at", cell),)))
        wave = wave_rng.sample(empty, min(len(empty), wave_rng.randint(1, 2)))
        for cell in wave:
            spawned += 1
            capacity = wave_rng.choice([8, 10, 12])
            train_id = f"train-{spawned}"
            arrivals = [Relation(train_id, "at", cell)]
            removals = []
            if waiting:
                who = waiting.pop(0)
                removals.append((who, "at", "depot"))
                arrivals.append(Relation(who, "at", cell))
            deltas.append(Delta(
                spawn=(Entity(train_id, "vehicle", template="train",
                              name=f"Train {spawned}",
                              components={"boardable": Boardable(capacity, crew_skill="conduct")},
                              state={"onboard": 0, "capacity": capacity,
                                     "crewed": False, "departed": False}),),
                add_rel=tuple(arrivals),
                del_rel=tuple(removals),
                set_state=(("scoreboard", "trains_spawned", spawned),),
            ))
        return deltas

    s.process(Process("rail_service", every_ms=25_000, fn=rail_service,
                      stop_when=lambda world:
                      world.get("scoreboard").state["evacuated"]
                      >= world.get("scoreboard").state["total"]))

    s.goal("first_wave", state_at_least("scoreboard", "evacuated", 20),
           "Evacuate the first 20 people.")
    s.goal("evacuate_all", state_at_least("scoreboard", "evacuated", n_civilians),
           f"Evacuate all {n_civilians} civilians.", deadline_ms=600_000)

    s.perception(PerceptionSpec(sight=2, minimap=True, minimap_radius=3))
    s.theme({
        "template:civilian": Glyph("🧍", "p", "#c8b6e8"),
        "template:marshal": Glyph("🦺", "M", "#e85d4c"),
        "template:conductor": Glyph("🧑‍✈️", "C", "#53d0f0"),
        "template:train": Glyph("🚆", "T", "#f0975e"),
        "template:rubble": Glyph("🪨", "X", "#8a8f9c"),
        "template:phone": Glyph("📱", "i"),
        "terrain:street": Glyph("", ".", "#1c2436"),
        "terrain:station": Glyph("", "S", "#4a4436"),
        "terrain:bridge": Glyph("", "=", "#4a3a28"),
        "terrain:park": Glyph("", ",", "#1e3323"),
        "terrain:river": Glyph("🌊", "~", "#173252"),
        "terrain:building": Glyph("", "#", "#141824"),
    })
    s.skin("city")
    s.policy(EventDriven(heartbeat_ms=5_000, batch_window_ms=400))
    s.config(RuntimeConfig(latencies={"local": Duration(150, 400),
                                      "radio": Duration(900, 1_500)}))
    s.meta(spotlight="c001")
    return s.build()


# ----------------------------------------------------------------- policies
def _parse_net(mem, messages, now):
    """Fold 'train@<cell> seats=<n>' messages into memory; remember the
    freshest new fact for relaying."""
    net = mem.setdefault("net", {})
    for message in messages:
        body = str(message.get("body", ""))
        if not body.startswith("train@"):
            continue
        try:
            loc, seats_part = body.split(" ")
            station = loc[len("train@"):]
            seats = int(seats_part.split("=")[1])
        except (ValueError, IndexError):
            continue
        heard_at = message.get("received_at", now)
        known = net.get(station)
        if known is None or heard_at >= known[0]:
            net[station] = (heard_at, seats)
            if seats > 0:
                mem["fresh"] = (station, seats)


def _best_station(mem, place, now, *, exclude=None):
    best = None
    for station, (heard_at, seats) in mem.get("net", {}).items():
        if seats <= 0 or now - heard_at > 60_000 or station == exclude:
            continue
        score = _dist(place, station) + (now - heard_at) / 4_000
        if best is None or score < best[0]:
            best = (score, station)
    return best[1] if best else None


def _bank(cell: str) -> int:
    return 0 if _xy(cell)[1] < RIVER_ROWS[0] else 1


def _heave_detour(place: str, target: str, mem):
    """If the walk to ``target`` crosses the river, a nearby buried bridge is
    worth clearing instead of trekking to the open east bridge. Returns the
    spur cell to stand on, or None."""
    if _bank(place) == _bank(target):
        return None
    x = _xy(place)[0]
    bridge_x = min(RUBBLE_BRIDGES, key=lambda bx: abs(x - bx))
    if bridge_x in mem.get("cleared", ()):
        return None
    if abs(x - bridge_x) > 6 or abs(x - BRIDGE_COLS[-1]) <= 8:
        return None  # the open bridge is close enough; just walk
    # north side: the street cell above the buried span; south side: the south
    # bridge cell itself — the only southern cell route-adjacent to the rubble
    spur_y = RIVER_ROWS[0] - 1 if _bank(place) == 0 else RIVER_ROWS[1]
    return f"metro:{bridge_x},{spur_y}"


def _next_contact(obs, mem):
    for tool in obs.tools:
        if tool["action"] == "call":
            choices = tool.get("params", {}).get("to", {}).get("choices") or []
            if choices:
                index = mem.get("contact_ix", 0) % len(choices)
                mem["contact_ix"] = index + 1
                return choices[index]
    return None


def solution_runners(scenario: Scenario) -> dict:
    def civilian(obs, mem):
        now = obs.time
        _parse_net(mem, obs.messages, now)
        place = obs.place.get("id", "")
        if obs.busy:
            fresh = mem.pop("fresh", None)  # relay news mid-walk: voice lane is free
            if fresh:
                contact = _next_contact(obs, mem)
                if contact:
                    return Act("call", {"to": contact,
                                        "body": f"train@{fresh[0]} seats={fresh[1]}"})
            return None
        if obs.aboard:
            return Sleep(15_000)

        train = next((v for v in obs.sight
                      if v.get("template") == "train" and v.get("at") == place
                      and not v.get("state", {}).get("departed")
                      and v.get("state", {}).get("onboard", 0)
                      < v.get("state", {}).get("capacity", 0)), None)
        if train:
            return Act("board", {"vehicle": train["id"]})

        # pitch in on nearby rubble (a few tries, then get on with your life)
        rubble = next((v for v in obs.sight if v.get("template") == "rubble"), None)
        if rubble and mem.get("heaves", 0) < 8 and _dist(place, rubble["at"]) <= 1:
            mem["heaves"] = mem.get("heaves", 0) + 1
            if mem["heaves"] == 1:
                return Act("say", {"body": f"help clear the rubble at {rubble['at']}!"})
            return Act("heave", {"rubble": rubble["id"]})

        target = _best_station(mem, place, now)
        if target and target != place:
            spur = _heave_detour(place, target, mem)
            if spur and mem.get("heaves", 0) < 8:
                if place == spur and rubble is None:
                    # we're at the bridge and the rubble is gone — it's clear
                    mem.setdefault("cleared", set()).add(_xy(spur)[0])
                elif place != spur:
                    return Act("move_to", {"dest": spur})
            return Act("move_to", {"dest": target})
        if target == place and not any(v.get("template") == "train" and v.get("at") == place
                                       for v in obs.sight):
            mem.get("net", {}).pop(place, None)  # stale rumor; forget it

        nearest = min(STATION_CELLS, key=lambda st: (_dist(place, st), st))
        if place != nearest and place not in STATION_CELLS:
            return Act("move_to", {"dest": nearest})
        return Sleep(5_000)  # wait at the platform and listen

    def marshal(obs, mem):
        now = obs.time
        _parse_net(mem, obs.messages, now)
        if obs.busy:
            return None
        place = obs.place.get("id", "")
        train = next((v for v in obs.sight
                      if v.get("template") == "train" and v.get("at") == place
                      and not v.get("state", {}).get("departed")), None)
        if train:
            seats = (train.get("state", {}).get("capacity", 0)
                     - train.get("state", {}).get("onboard", 0))
            last_time, last_seats = mem.get("radioed", (-10**9, None))
            if seats != last_seats or now - last_time > 8_000:
                mem["radioed"] = (now, seats)
                return Act("radio", {"body": f"train@{place} seats={seats}"})
        else:
            mem.get("net", {}).pop(place, None)
        best = _best_station(mem, place, now, exclude=place)
        if best and now - mem.get("said_t", -10**9) > 6_000:
            mem["said_t"] = now
            _, seats = mem["net"][best]
            return Act("say", {"body": f"train@{best} seats={seats}"})
        return Sleep(3_000)

    def conductor(obs, mem):
        if obs.busy:
            return None
        if not obs.aboard:
            mem.pop("last_train", None)
            place = obs.place.get("id", "")
            if not obs.exits:
                return Sleep(6_000)  # at the depot, riding the line back in
            train_here = next((v for v in obs.sight
                               if v.get("template") == "train" and v.get("at") == place
                               and not v.get("state", {}).get("departed")), None)
            if train_here and not train_here.get("state", {}).get("crewed"):
                return Act("board", {"vehicle": train_here["id"]})
            if train_here:
                mem["seek"] = mem.get("seek", 0) + 1
            station_ix = (_stable_hash(obs.agent) + mem.get("seek", 0)) % len(STATION_CELLS)
            target = STATION_CELLS[station_ix]
            if place != target:
                return Act("move_to", {"dest": target})
            return Sleep(4_000)
        if mem.get("last_train") != obs.aboard["id"]:
            mem["last_train"] = obs.aboard["id"]
            mem["boarded_at"] = obs.time
            return Sleep(15_000)  # boarding window
        if obs.time - mem["boarded_at"] >= 14_000:
            return Act("depart", {"train": obs.aboard["id"]})
        return Sleep(4_000)

    runners = {}
    for agent_id in scenario.agent_ids:
        entity = scenario.world.get(agent_id)
        if entity.has_tag("skill:conduct"):
            runners[agent_id] = PolicyRunner(conductor)
        elif entity.template == "marshal":
            runners[agent_id] = PolicyRunner(marshal)
        else:
            runners[agent_id] = PolicyRunner(civilian)
    return runners
