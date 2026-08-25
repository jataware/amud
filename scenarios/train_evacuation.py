"""Train evacuation: a crowd flees the city by conductor-driven trains.

People scatter across a street grid; capacity-limited trains wait at the four
corners. Anyone can board a seat; a conductor boards the cab, which flips the
train's public ``crewed`` state — the signal that it can depart. Departing
evacuates (despawns) everyone in the seats, and the conductor leaves *with*
the train: they ride to the off-map depot and come back with the next
service. Seats are scarce on purpose: 4 trains x 9 seats for 36 passengers,
so if the crowd bunches at the nearest corner, someone gets bounced and has
to cross town. Phones connect random contacts — word of which trains are
filling up travels socially, not globally.

Exercises: capacity contention at scale, macro-movement, role-gated actions,
crewed vehicles, point-to-point comms, and a crowd-sized population.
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
from warren.core.predicates import Aboard
from warren.mechanics import Boardable, Carryable, Phone, comms_pack, vehicles_pack
from warren.perception import Glyph, PerceptionSpec
from warren.runtime import Act, EventDriven, RuntimeConfig, Sleep
from warren.runtime.goals import state_at_least
from warren.space import GridSpace, Terrain, move_to_action
from warren.agents import PolicyRunner

STREET = Terrain("street")
CORNERS = [(0, 0), (0, 9), (9, 0), (9, 9)]


def depart_action() -> ActionSchema:
    """Drive the train out: passengers evacuate; the crew leave with the train
    and ride back to the depot, returning with the next service."""

    def do_depart(ctx):
        from warren.core import Relation

        train = ctx.entity("$train")
        aboard = [e for e in ctx.world.occupants(train.id) if e.kind == "agent"]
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
        duration=Duration(4_500, 5_500),
        describe="Drive this train out of the city with everyone aboard. "
                 "You leave with it and return with the next service.",
    )


def build_scenario(seed: int = 0, *, n_people: int = 40, n_conductors: int = 4,
                   capacity: int = 9, phone_fraction: float = 0.5,
                   contacts_each: int = 3) -> Scenario:
    rng = random.Random(seed)
    s = ScenarioDef("train_evacuation",
                    desc="Evacuate everyone by train before the city floods.")
    s.space(GridSpace("city", rows=["." * 10] * 10, legend={".": STREET}))
    s.entity("depot", "place", name="rail depot",
             desc="Off-map staging where departed trains and their crews turn around.")

    for index, (x, y) in enumerate(CORNERS):
        train_id = f"train-{index + 1}"
        s.vehicle(train_id, template="train", name=f"Train {index + 1}",
                  at=f"city:{x},{y}",
                  components=[Boardable(capacity, crew_skill="conduct")],
                  state={"onboard": 0, "capacity": capacity,
                         "crewed": False, "departed": False})
        s.world.get(f"city:{x},{y}").tags = frozenset({"poi"})
        s.world.get(f"city:{x},{y}").name = f"corner station {index + 1}"

    people = [f"p{index + 1:02d}" for index in range(n_people)]
    conductors = set(rng.sample(people, n_conductors))
    for person in people:
        x, y = rng.randrange(10), rng.randrange(10)
        is_conductor = person in conductors
        s.agent(person,
                template="conductor" if is_conductor else "citizen",
                name=person,
                skills=["conduct"] if is_conductor else [],
                at=f"city:{x},{y}")
    for person in people:
        if rng.random() < phone_fraction:
            phone_id = f"phone-{person}"
            s.item(phone_id, template="phone", name="phone",
                   components=[Carryable(), Phone()])
            s.relation(person, "holds", phone_id)
            for contact in rng.sample([p for p in people if p != person], contacts_each):
                s.relation(person, "contact", contact)

    passengers = n_people - n_conductors
    s.entity("scoreboard", "meta",
             state={"evacuated": 0, "total": passengers, "trains_spawned": len(CORNERS)})

    s.use(vehicles_pack(board_ms=Duration(600, 950)),
          comms_pack(say=True, radio=False, phone=True))
    s.action(move_to_action(hop_ms=Duration(800, 1_400)))
    s.action(depart_action())

    # The rail line keeps running: empty corner platforms get a fresh train,
    # and conductors waiting at the depot ride back in with it (or step out
    # to crew a parked train that has none).
    def rail_line(world, time, rng):
        from warren.core import Entity, Relation

        board = world.get("scoreboard")
        spawned = board.state["trains_spawned"]
        waiting = sorted(e.id for e in world.occupants("depot") if e.kind == "agent")
        deltas = []
        for x, y in CORNERS:
            cell = f"city:{x},{y}"
            parked = next((e for e in world.occupants(cell) if e.has("boardable")), None)
            if parked is not None:
                if (waiting and not parked.state.get("crewed")
                        and not parked.state.get("departed")):
                    who = waiting.pop(0)
                    deltas.append(Delta(del_rel=((who, "at", "depot"),),
                                        add_rel=(Relation(who, "at", cell),)))
                continue
            spawned += 1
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

    from warren.runtime import Process
    s.process(Process("rail_line", every_ms=40_000, fn=rail_line,
                      stop_when=lambda world:
                      world.get("scoreboard").state["evacuated"]
                      >= world.get("scoreboard").state["total"]))

    s.goal("first_wave", state_at_least("scoreboard", "evacuated", 10),
           "Evacuate the first 10 people.")
    s.goal("evacuate_all", state_at_least("scoreboard", "evacuated", passengers),
           f"Evacuate all {passengers} passengers.", deadline_ms=600_000)

    s.perception(PerceptionSpec(sight=2, minimap=True, minimap_radius=3))
    s.theme({
        "template:citizen": Glyph("🧍", "p", "#e8c468"),
        "template:conductor": Glyph("🧑‍✈️", "C", "#53d0f0"),
        "template:train": Glyph("🚆", "T", "#f0975e"),
        "template:phone": Glyph("📱", "i"),
        "terrain:street": Glyph("", ".", "#1c2436"),
    })
    s.skin("city")
    s.policy(EventDriven(heartbeat_ms=6_000, batch_window_ms=500))
    s.config(RuntimeConfig(latencies={"local": Duration(200, 500),
                                      "radio": Duration(900, 1_500)}))
    s.meta(spotlight="p01")
    return s.build()


def nearest_corner(place_id: str) -> str:
    x, y = (int(v) for v in place_id.split(":")[1].split(","))
    best = min(CORNERS, key=lambda c: max(abs(c[0] - x), abs(c[1] - y)))
    return f"city:{best[0]},{best[1]}"


def solution_runners(scenario: Scenario) -> dict:
    """Everyone walks to their nearest corner and boards; conductors give the
    crowd time, then depart. Full trains push stragglers to other corners."""

    def citizen(obs, mem):
        if obs.busy:
            return None  # already walking; re-decide on arrival
        if obs.aboard:
            return Sleep(10_000)  # aboard; ride it out
        place = obs.place.get("id", "")
        train_here = next((v for v in obs.sight
                           if v.get("template") == "train" and v.get("at") == place), None)
        if train_here:
            state = train_here.get("state", {})
            if state.get("onboard", 0) < state.get("capacity", 0):
                return Act("board", {"vehicle": train_here["id"]})
            # full: walk to another corner
            corners = [f"city:{x},{y}" for x, y in CORNERS]
            corners.remove(place)
            return Act("move_to", {"dest": corners[_stable_hash(obs.agent) % len(corners)]})
        target = nearest_corner(place)
        if place != target:
            return Act("move_to", {"dest": target})
        return Sleep(4_000)  # at an empty corner; wait for a train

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
                # cab's taken — try the next corner over
                mem["seek"] = mem.get("seek", 0) + 1
            corner_ix = (_stable_hash(obs.agent) + mem.get("seek", 0)) % len(CORNERS)
            x, y = CORNERS[corner_ix]
            target = f"city:{x},{y}"
            if place != target:
                return Act("move_to", {"dest": target})
            return Sleep(4_000)
        # aboard: give the crowd time to board this train, then go
        if mem.get("last_train") != obs.aboard["id"]:
            mem["last_train"] = obs.aboard["id"]
            mem["boarded_at"] = obs.time
            return Sleep(20_000)
        if obs.time - mem["boarded_at"] >= 19_000:
            return Act("depart", {"train": obs.aboard["id"]})
        return Sleep(5_000)

    runners = {}
    for agent_id in scenario.agent_ids:
        entity = scenario.world.get(agent_id)
        runners[agent_id] = PolicyRunner(
            conductor if entity.has_tag("skill:conduct") else citizen)
    return runners
