"""FORGE: an industrial-base economy across a six-zone theater.

The largest WARREN scenario: ~100 agents run a three-tier production chain
across six linked zones — mining highlands, a contested frontier, a forest,
a valley junction, an industrial city, and a port — while raiders prey on
the roads between them.

    frontier (rich ore + sulfur, raider camps, militia outpost)
        │ mountain pass
    ridge (ore + coal, mining camp) ══ crossroads (bridges, roadhouse) ══ forgeton (smelters, plants)
                                          ║                                  ║ highway
                                       pinewood (sulfur pits)             port (assembly, export dock)

The economy: miners fill depots; truck convoys haul ore/coal/sulfur to
Forgeton, whose auto-producers smelt plates and make chemicals, parts, and
charges; a second leg hauls intermediates to Port Azure, where the assembly
hall builds interceptors and export officers load them onto scheduled ships.
Raiders siphon parked trucks, mug couriers, and sabotage bridges; militia
patrol, escorts fight, engineers repair. Dispatchers narrate depot levels on
the radio, so information about where things are needed travels socially.

Exercises: multi-zone worlds, a deep dependency chain (ore → plate → parts/
charge → interceptor → shipped), driveable cargo vehicles, open-world combat
with looting, infrastructure sabotage/repair under contention, and ~100
heterogeneous roles — the FORGE environment of the DICE proposal at
prototype scale, designed to grow by parameter.
"""
from __future__ import annotations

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
)
from warren.core.actions import Plan, PlanStep
from warren.core.ctx import Check, OK
from warren.core.predicates import Aboard, Colocated, RouteOpen
from warren.mechanics import (
    Blocks,
    Boardable,
    Combatant,
    Damageable,
    ProduceRecipe,
    Radio,
    RepairTool,
    ResourceNode,
    Stockpile,
    comms_pack,
    damage_pack,
    encounters_pack,
    production_pack,
    resources_pack,
    vehicles_pack,
)
from warren.mechanics.damage import sync_blocks_fx
from warren.mechanics.encounters import not_in_battle
from warren.perception import Glyph, PerceptionSpec
from warren.runtime import Act, EventDriven, Process, RuntimeConfig, Sleep
from warren.runtime.goals import state_at_least
from warren.space import GridSpace, Terrain, link, move_to_action
from warren.space.path import find_path
from warren.agents import PolicyRunner

# ------------------------------------------------------------------ terrain
ROCK = Terrain("rock", walkable=False)
DIRT = Terrain("dirt", cost=2)
ROAD = Terrain("road", cost=1)
TREES = Terrain("trees", cost=3)
WATER = Terrain("water", walkable=False)
SPAN = Terrain("span", cost=1)          # bridge deck
BLOCK = Terrain("block", walkable=False)  # city buildings

LEGEND = {"#": ROCK, ".": DIRT, "r": ROAD, "t": TREES, "~": WATER,
          "=": SPAN, "B": BLOCK}

RESOURCES = ["iron_ore", "coal", "sulfur", "iron_plate", "chemicals",
             "mech_parts", "charge", "interceptor"]

PRODUCE = [
    ProduceRecipe("smelt", ("smelter",), {"iron_ore": 2}, {"iron_plate": 1},
                  fuel={"coal": 1}),
    ProduceRecipe("synthesize", ("chem_plant",), {"sulfur": 2}, {"chemicals": 2},
                  fuel={"coal": 1}),
    ProduceRecipe("machine", ("parts_plant",), {"iron_plate": 2}, {"mech_parts": 1}),
    ProduceRecipe("fill", ("munitions_plant",), {"iron_plate": 1, "chemicals": 2},
                  {"charge": 1}),
    ProduceRecipe("assemble", ("assembly_hall",),
                  {"mech_parts": 3, "charge": 2, "iron_plate": 1}, {"interceptor": 1}),
]

RECOVER_MS = 60_000          # knocked-out agents come around after a minute
SHIP_EVERY_MS = 75_000       # export ship calls at the dock
RAID_HAUL = 12               # how much a raider siphons before running home


# ---------------------------------------------------------------- zone maps
def _frame(w: int, h: int, fill: str = ".") -> list[list[str]]:
    grid = [[fill] * w for _ in range(h)]
    for x in range(w):
        grid[0][x] = grid[h - 1][x] = "#"
    for y in range(h):
        grid[y][0] = grid[y][w - 1] = "#"
    return grid


def _road_cross(grid: list[list[str]], *, horiz: int | None, vert: int | None) -> None:
    w, h = len(grid[0]), len(grid)
    if horiz is not None:
        for x in range(w):
            if grid[horiz][x] != "~":
                grid[horiz][x] = "r"
    if vert is not None:
        for y in range(h):
            if grid[y][vert] != "~":
                grid[y][vert] = "r"


def _splash(grid, cells: list[tuple[int, int]], ch: str) -> None:
    for x, y in cells:
        grid[y][x] = ch


def _rows(grid) -> list[str]:
    return ["".join(row) for row in grid]


def _ridge_rows(w=22, h=14) -> list[str]:
    g = _frame(w, h)
    _road_cross(g, horiz=h // 2, vert=w // 2)
    # rock outcrops flanking the veins
    _splash(g, [(3, 2), (4, 2), (5, 2), (3, 3), (16, 2), (17, 2), (17, 3),
                (3, 10), (3, 11), (4, 11), (16, 10), (17, 10), (17, 11)], "#")
    g[0][w // 2] = "r"          # north gate: pass to the frontier
    g[h // 2][w - 1] = "r"      # east gate: crossroads
    return _rows(g)


def _frontier_rows(w=22, h=14) -> list[str]:
    g = _frame(w, h)
    _road_cross(g, horiz=None, vert=w // 2)
    _splash(g, [(4, 3), (5, 3), (4, 4), (15, 3), (16, 3), (16, 4),
                (4, 9), (5, 9), (5, 10), (15, 9), (16, 9), (15, 10),
                (9, 6), (12, 7)], "#")
    g[h - 1][w // 2] = "r"      # south gate: the pass down to ridge
    return _rows(g)


def _pinewood_rows(w=18, h=12) -> list[str]:
    g = _frame(w, h, fill="t")
    _road_cross(g, horiz=h // 2, vert=None)
    for y in range(1, h - 1):    # a clearing along the road
        for x in range(1, w - 1):
            if abs(y - h // 2) <= 1 and 2 <= x <= w - 3:
                if g[y][x] == "t":
                    g[y][x] = "."
    g[h // 2][w - 1] = "r"      # east gate: crossroads
    return _rows(g)


CREEK_X = 11


def _crossroads_rows(w=18, h=14) -> list[str]:
    g = _frame(w, h)
    # a stream cuts the valley north-south, crossed by two bridges
    for y in range(1, h - 1):
        g[y][CREEK_X] = "~"
    _road_cross(g, horiz=h // 2, vert=w // 2)
    g[h // 2][CREEK_X] = "="                 # main-road bridge
    g[2][CREEK_X] = "="                      # north footbridge
    for x in range(1, w - 1):                # spur road to the footbridge
        if g[2][x] == ".":
            g[2][x] = "r"
    g[h // 2][0] = "r"          # west gate: ridge
    g[h // 2][w - 1] = "r"      # east gate: forgeton
    g[h - 1][w // 2] = "r"      # south gate: pinewood
    return _rows(g)


def _city_rows(w, h, *, gates: list[tuple[int, int]]) -> list[str]:
    g = _frame(w, h)
    for y in range(1, h - 1):   # city blocks with a road lattice
        for x in range(1, w - 1):
            g[y][x] = "B" if (x % 4 != 0 and y % 3 != 0) else "r"
    for y in range(1, h - 1):   # carve a plaza at the center
        for x in range(1, w - 1):
            if abs(x - w // 2) <= 2 and abs(y - h // 2) <= 1:
                g[y][x] = "."
    for x, y in gates:          # gate cells sit on the border frame
        g[y][x] = "r"
    return _rows(g)


ZONES: dict[str, list[str]] = {}


def _compile_zones(s: ScenarioDef) -> None:
    ZONES.clear()
    ZONES.update({
        "ridge": _ridge_rows(),
        "frontier": _frontier_rows(),
        "pinewood": _pinewood_rows(),
        "crossroads": _crossroads_rows(),
        "forgeton": _city_rows(26, 16, gates=[(0, 6), (12, 15)]),
        "port": _city_rows(22, 13, gates=[(12, 0)]),
    })
    for name, rows in ZONES.items():
        s.space(GridSpace(name, rows=rows, legend=LEGEND))
    for (za, xa, ya), (zb, xb, yb) in GATE_PAIRS:
        link(s.world, f"{za}:{xa},{ya}", f"{zb}:{xb},{yb}", cost=1)


GATE_PAIRS = [
    (("ridge", 11, 0), ("frontier", 11, 13)),      # the pass
    (("ridge", 21, 7), ("crossroads", 0, 7)),      # west valley road
    (("pinewood", 17, 6), ("crossroads", 9, 13)),  # forest road
    (("crossroads", 17, 7), ("forgeton", 0, 6)),   # valley -> city
    (("forgeton", 12, 15), ("port", 12, 0)),       # the highway
]

# named points of interest (zone, x, y) used by policies and the viewer
POI = {
    "mining_camp":    ("ridge", 8, 7),
    "ridge_depot":    ("ridge", 9, 7),
    "frontier_post":  ("frontier", 11, 11),
    "raider_hollow":  ("frontier", 3, 11),
    "pinewood_camp":  ("pinewood", 8, 6),
    "roadhouse":      ("crossroads", 7, 7),
    "city_depot":     ("forgeton", 13, 8),
    "smelter_row":    ("forgeton", 9, 6),
    "dock_depot":     ("port", 11, 6),
    "export_dock":    ("port", 12, 6),
}


def _cell(name: str) -> str:
    zone, x, y = POI[name]
    return f"{zone}:{x},{y}"


# ---------------------------------------------------------------- verbs
def drive_to_action() -> ActionSchema:
    """Macro-movement for a crewed truck: the driver plans a route and the
    vehicle (with everyone and everything aboard) rolls hop by hop."""

    def crewed_by_actor(ctx) -> Check:
        vehicle = ctx.entity("$truck")
        if not vehicle.state.get("crewed"):
            return Check(False, "no_driver_in_cab")
        return OK

    from warren.core.effects import PlaceAt
    from warren.space.move import ReachablePlace

    def build_plan(ctx) -> Plan | None:
        truck = ctx.ref("$truck")
        here = ctx.world.place_of(truck)
        dest = ctx.ref("$dest")
        path = find_path(ctx.world, here, dest) if here else None
        if not path or len(path) < 2:
            return None
        steps = []
        for prev, nxt in zip(path, path[1:]):
            route = ctx.world.relation(prev, "route", nxt)
            cost = int(route.props.get("cost", 1)) if route else 1
            steps.append(PlanStep(
                delay_ms=int(Duration(380, 520).sample(ctx.rng)) * cost,
                effects=(PlaceAt("$truck", nxt),),
                guard=RouteOpen(nxt, src="$truck"),
                label=f"arrived:{nxt}" if nxt == dest else f"passed:{nxt}",
            ))
        return Plan(tuple(steps))

    return ActionSchema(
        name="drive_to",
        params={
            "truck": EntityParam(comp="boardable", scope="world",
                                 doc="The truck you are driving."),
            "dest": ReachablePlace(doc="Anywhere road-reachable."),
        },
        require=[Aboard("$truck"), HasSkill("drive"), crewed_by_actor],
        plan=build_plan,
        describe="Drive {truck} to {dest}.",
    )


def rob_action() -> ActionSchema:
    """Take everything a knocked-out victim carries. Raider bread and
    butter; also how militia confiscate stolen goods back."""

    def do_rob(ctx) -> Delta:
        victim = ctx.entity("$victim")
        ops = []
        for resource in RESOURCES:
            amount = int(victim.state.get(resource, 0))
            if amount > 0:
                ops.append((victim.id, resource, -amount))
                ops.append((ctx.actor, resource, amount))
        if not ops:
            from warren.core.ctx import MechanicsError
            raise MechanicsError("nothing_to_take")
        return Delta(inc_state=tuple(ops))

    def is_down(ctx, entity) -> bool:
        return entity.kind == "agent" and bool(entity.state.get("fainted"))

    return ActionSchema(
        name="rob",
        params={"victim": EntityParam(kind="agent", scope="colocated", where=is_down,
                                      doc="Someone down on the ground here.")},
        require=[Colocated("$victim"), not_in_battle],
        effects=[Fx(do_rob, at=lambda ctx: {("state", ctx.ref("$victim"), "*"),
                                            ("state", ctx.actor, "*")})],
        duration=Duration(1_200, 1_800),
        describe="Strip everything {victim} is carrying.",
    )


def sabotage_action() -> ActionSchema:
    def do_sabotage(ctx) -> Delta:
        target = ctx.entity("$target")
        fld = target.component("damageable").fld
        current = int(target.state.get(fld, 0))
        return Delta(set_state=((target.id, fld, max(0, current - 1)),))

    return ActionSchema(
        name="sabotage",
        params={"target": EntityParam(comp="damageable", scope="colocated",
                                      doc="Infrastructure here.")},
        require=[HasSkill("raid"), Colocated("$target"), not_in_battle],
        effects=[Fx(do_sabotage, at=lambda ctx: {("state", ctx.ref("$target"), "integrity")}),
                 sync_blocks_fx("$target")],
        duration=Duration(2_500, 3_500),
        describe="Wreck {target}.",
    )


# ---------------------------------------------------------------- build
def build_scenario(seed: int = 0, *, quota: int = 8, deadline_ms: int = 900_000,
                   n_raiders: int = 12) -> Scenario:
    s = ScenarioDef(
        "forge",
        desc="Run a three-tier war economy across six zones — mine, haul, smelt, "
             "assemble, ship — while raiders work the roads.")
    _compile_zones(s)

    for name in POI:
        cell = _cell(name)
        s.world.get(cell).tags = frozenset({"poi"})
        s.world.get(cell).name = name.replace("_", " ")

    # ---- resource nodes -------------------------------------------------
    nodes = [
        ("vein-r1", "ore_vein", "iron_ore", ("ridge", 4, 3), 600),
        ("vein-r2", "ore_vein", "iron_ore", ("ridge", 16, 3), 600),
        ("vein-r3", "ore_vein", "iron_ore", ("ridge", 4, 10), 500),
        ("seam-r1", "coal_seam", "coal", ("ridge", 16, 11), 700),
        ("seam-r2", "coal_seam", "coal", ("ridge", 6, 11), 700),
        ("vein-f1", "ore_vein", "iron_ore", ("frontier", 5, 4), 1000),
        ("vein-f2", "ore_vein", "iron_ore", ("frontier", 15, 4), 1000),
        ("pit-f1", "sulfur_pit", "sulfur", ("frontier", 7, 10), 700),
        ("pit-p1", "sulfur_pit", "sulfur", ("pinewood", 4, 5), 500),
        ("pit-p2", "sulfur_pit", "sulfur", ("pinewood", 13, 7), 500),
    ]
    for node_id, template, resource, (zone, x, y), stock in nodes:
        s.fixture(node_id, template=template, name=template.replace("_", " "),
                  at=f"{zone}:{x},{y}",
                  components=[ResourceNode(resource, per_gather=4)],
                  state={resource: stock})

    # ---- depots ---------------------------------------------------------
    depots = [
        ("ridge-depot", "depot", "ridge_depot", ("iron_ore", "coal")),
        ("pine-depot", "depot", "pinewood_camp", ("sulfur",)),
        ("city-depot", "depot", "city_depot", tuple(RESOURCES)),
        ("dock-depot", "depot", "dock_depot", tuple(RESOURCES)),
        ("post-depot", "depot", "frontier_post", ("iron_ore", "sulfur")),
        ("raider-stash", "depot", "raider_hollow", tuple(RESOURCES)),
        ("roadhouse-store", "depot", "roadhouse", tuple(RESOURCES)),
    ]
    for depot_id, template, poi, accepted in depots:
        s.fixture(depot_id, template=template, name=depot_id.replace("-", " "),
                  at=_cell(poi), components=[Stockpile(accepted)],
                  state={r: 0 for r in accepted})

    # ---- plants ---------------------------------------------------------
    fz = "forgeton"
    plants = [
        ("smelter-1", "smelter", (fz, 8, 6)),
        ("smelter-2", "smelter", (fz, 10, 6)),
        ("chem-1", "chem_plant", (fz, 16, 6)),
        ("parts-1", "parts_plant", (fz, 8, 9)),
        ("munitions-1", "munitions_plant", (fz, 16, 9)),
        ("assembly-1", "assembly_hall", ("port", 9, 6)),
    ]
    from warren.mechanics import Producer
    for plant_id, template, (zone, x, y) in plants:
        s.fixture(plant_id, template=template, name=template.replace("_", " "),
                  at=f"{zone}:{x},{y}",
                  components=[Producer(tuple(r.name for r in PRODUCE)),
                              Stockpile(tuple(RESOURCES))],
                  state={r: 0 for r in RESOURCES})
        s.world.get(f"{zone}:{x},{y}").tags = frozenset({"poi"})
        s.world.get(f"{zone}:{x},{y}").name = plant_id

    # ---- bridges (sabotage targets) ------------------------------------
    bridges = [
        ("bridge-main", ("crossroads", CREEK_X, 7)),
        ("bridge-foot", ("crossroads", CREEK_X, 2)),
    ]
    for bridge_id, (zone, x, y) in bridges:
        cell = f"{zone}:{x},{y}"
        # a wrecked span severs only its EAST approach: the crossing closes,
        # but the deck stays reachable from the west bank so repair crews
        # (based at the roadhouse) can stand on it and work
        s.fixture(bridge_id, template="bridge", name=bridge_id.replace("-", " "),
                  at=cell,
                  components=[Damageable(),
                              Blocks(routes=((cell, f"{zone}:{x + 1},{y}"),), min=1)],
                  state={"integrity": 2, "max_integrity": 2})

    # ---- trucks ---------------------------------------------------------
    trucks = [("truck-1", "ridge_depot"), ("truck-2", "ridge_depot"),
              ("truck-3", "pinewood_camp"), ("truck-4", "city_depot"),
              ("truck-5", "city_depot"), ("truck-6", "dock_depot")]
    for truck_id, poi in trucks:
        s.vehicle(truck_id, template="truck", name=truck_id,
                  at=_cell(poi),
                  components=[Boardable(2, crew_skill="drive"),
                              Stockpile(tuple(RESOURCES), capacity=60)],
                  state={"onboard": 0, "capacity": 2, "crewed": False,
                         **{r: 0 for r in RESOURCES}})

    # ---- people ---------------------------------------------------------
    worker = dict(components=[Combatant(attack=1, defense=1)], state={"hp": 6, "max_hp": 6})
    fighter = dict(components=[Combatant(attack=4, defense=3)], state={"hp": 14, "max_hp": 14})
    raider_kit = dict(components=[Combatant(attack=3, defense=2)], state={"hp": 9, "max_hp": 9})

    def crowd(prefix, n, template, poi, *, skills=(), npc=False, kit=worker,
              radio=None):
        for index in range(1, n + 1):
            agent_id = f"{prefix}{index:02d}"
            components = list(kit["components"])
            if radio:
                components = components + [Radio(channel=radio)]
            s.agent(agent_id, template=template, name=agent_id, at=_cell(poi),
                    skills=list(skills), npc=npc,
                    components=components, state=dict(kit["state"]))

    crowd("miner-r", 12, "miner", "mining_camp")
    crowd("miner-f", 6, "miner", "frontier_post")
    crowd("wood-", 6, "miner", "pinewood_camp")
    crowd("hauler-r", 4, "hauler", "ridge_depot", skills=["drive"], radio="dispatch")
    crowd("hauler-p", 2, "hauler", "pinewood_camp", skills=["drive"], radio="dispatch")
    crowd("hauler-c", 4, "hauler", "city_depot", skills=["drive"], radio="dispatch")
    crowd("hauler-d", 2, "hauler", "dock_depot", skills=["drive"], radio="dispatch")
    crowd("op-f", 8, "operator", "city_depot")
    crowd("op-a", 4, "operator", "dock_depot")
    crowd("porter-", 6, "porter", "city_depot")
    crowd("militia-", 8, "militia", "roadhouse", kit=fighter, radio="militia")
    crowd("guard-", 4, "militia", "frontier_post", kit=fighter, radio="militia")
    crowd("engineer-", 4, "engineer", "roadhouse")
    crowd("dispatch-", 4, "dispatcher", "city_depot", radio="dispatch")
    crowd("export-", 2, "officer", "dock_depot", radio="dispatch")
    crowd("raider-", n_raiders, "raider", "frontier_post", skills=["raid"],
          npc=True, kit=raider_kit)

    for index in range(1, 5):   # engineers carry their own toolkits
        kit_id = f"toolkit-{index}"
        s.item(kit_id, template="toolkit", name="toolkit",
               components=[RepairTool(power=1)])
        s.relation(f"engineer-{index:02d}", "holds", kit_id)

    s.entity("scoreboard", "meta",
             state={"delivered": 0, "stolen": 0, "ships": 0})

    # ---- packs & verbs --------------------------------------------------
    s.use(
        production_pack(produce=PRODUCE, gather_ms=Duration(1_400, 2_000),
                        auto_produce_every_ms=3_500),
        resources_pack(RESOURCES, transfer_ms=Duration(500, 800)),
        vehicles_pack(board_ms=Duration(500, 800)),
        damage_pack(repair_ms=Duration(3_000, 4_000)),
        comms_pack(say=True, radio=True),
        encounters_pack(strike_ms=Duration(900, 1_300)),
    )
    s.action(move_to_action(hop_ms=Duration(650, 950), hop_guard=not_in_battle))
    s.action(drive_to_action())
    s.action(rob_action())
    s.action(sabotage_action())

    # ---- processes ------------------------------------------------------
    def export_ship(world, time, rng):
        dock = world.get("dock-depot")
        onboard = int(dock.state.get("interceptor", 0))
        if onboard <= 0:
            return None
        return Delta(
            inc_state=(("dock-depot", "interceptor", -onboard),
                       ("scoreboard", "delivered", onboard),
                       ("scoreboard", "ships", 1)),
        )

    def recovery(world, time, rng):
        from warren.core import Relation

        deltas = []
        for entity in world.by_kind("agent"):
            if not entity.state.get("fainted"):
                continue
            since = int(entity.state.get("_downed_at", -1))
            if since < 0:
                deltas.append(Delta(set_state=((entity.id, "_downed_at", time),)))
                continue
            if time - since < RECOVER_MS:
                continue
            home = ("raider_hollow" if entity.template == "raider" else "roadhouse")
            deltas.append(Delta(
                set_state=((entity.id, "fainted", False),
                           (entity.id, "hp", int(entity.state.get("max_hp", 6))),
                           (entity.id, "_downed_at", -1)),
                del_rel=tuple((r.src, r.kind, r.dst)
                              for r in world.relations_from(entity.id, "at")),
                add_rel=(Relation(entity.id, "at", _cell(home)),),
            ))
        return deltas

    def raid_ledger(world, time, rng):
        # everything banked in the raiders' hollow counts as stolen
        total = sum(int(world.get("raider-stash").state.get(r, 0)) for r in RESOURCES)
        if total != int(world.get("scoreboard").state.get("stolen", 0)):
            return Delta(set_state=(("scoreboard", "stolen", total),))
        return None

    s.process(Process("export_ship", every_ms=SHIP_EVERY_MS, fn=export_ship))
    s.process(Process("recovery", every_ms=5_000, fn=recovery))
    s.process(Process("raid_ledger", every_ms=10_000, fn=raid_ledger))

    # ---- goals ----------------------------------------------------------
    s.goal("first_shipment", state_at_least("scoreboard", "delivered", 1),
           "Ship the first interceptor from Port Azure.")
    s.goal("quota", state_at_least("scoreboard", "delivered", quota),
           f"Deliver {quota} interceptors before the deadline.",
           deadline_ms=deadline_ms)

    # ---- presentation ---------------------------------------------------
    s.perception(PerceptionSpec(sight=3, minimap=True, minimap_radius=3))
    s.theme({
        "template:miner": Glyph("⛏️", "m", "#c8a468"),
        "template:hauler": Glyph("🚚", "h", "#e8c468"),
        "template:operator": Glyph("🧑‍🏭", "o", "#8fd0f0"),
        "template:porter": Glyph("🧍", "p", "#b0b8c8"),
        "template:militia": Glyph("🛡️", "M", "#53d0f0"),
        "template:engineer": Glyph("🧑‍🔧", "E", "#f0c46c"),
        "template:dispatcher": Glyph("📻", "D", "#c8b6e8"),
        "template:officer": Glyph("🧑‍✈️", "O", "#5fd68a"),
        "template:raider": Glyph("🏴‍☠️", "R", "#e85d4c"),
        "template:truck": Glyph("🚛", "T", "#f0975e"),
        "template:ore_vein": Glyph("⛰️", "v", "#9ab0c8"),
        "template:coal_seam": Glyph("🪨", "c", "#5a6070"),
        "template:sulfur_pit": Glyph("🟡", "s", "#e8d44c"),
        "template:depot": Glyph("📦", "d", "#b58a3c"),
        "template:smelter": Glyph("🏭", "F", "#d0703a"),
        "template:chem_plant": Glyph("⚗️", "C", "#8cf0b0"),
        "template:parts_plant": Glyph("⚙️", "P", "#a8b0c0"),
        "template:munitions_plant": Glyph("🧨", "N", "#f07a5e"),
        "template:assembly_hall": Glyph("🛠️", "A", "#a99cf0"),
        "template:bridge": Glyph("🌉", "=", "#a99cf0"),
        "template:toolkit": Glyph("🧰", "k"),
        "terrain:rock": Glyph("", "#", "#3a3f4c"),
        "terrain:dirt": Glyph("", ".", "#4a4030"),
        "terrain:road": Glyph("", "r", "#565048"),
        "terrain:trees": Glyph("🌲", "t", "#1e3323"),
        "terrain:water": Glyph("🌊", "~", "#173252"),
        "terrain:span": Glyph("", "=", "#6a5a40"),
        "terrain:block": Glyph("", "B", "#2c3040"),
    })
    s.policy(EventDriven(heartbeat_ms=6_000, batch_window_ms=400))
    s.config(RuntimeConfig(latencies={"local": Duration(150, 400),
                                      "radio": Duration(800, 1_400)}))
    s.skin("forge")
    s.meta(spotlight="hauler-r01",
           space_layout={"frontier": [0, 0], "ridge": [0, 1], "crossroads": [1, 1],
                         "pinewood": [1, 2], "forgeton": [2, 1], "port": [2, 2]})
    return s.build()


# ---------------------------------------------------------------- policies
def _me(obs) -> dict:
    return obs.you.get("state", {})


def _carrying(obs, resources=RESOURCES) -> int:
    me = _me(obs)
    return sum(int(me.get(r, 0)) for r in resources)


def _sight(obs, **match):
    for seen in obs.sight:
        if all(seen.get(k) == v for k, v in match.items()):
            return seen
    return None


def _downed(obs):
    return bool(_me(obs).get("fainted"))


def solution_runners(scenario: Scenario) -> dict:
    """~100 scripted role policies that run the whole economy. They are the
    acceptance test, the demo crew, and the benchmark load."""

    home_vein = {}
    ridge_veins = ["vein-r1", "vein-r2", "vein-r3", "seam-r1", "seam-r2"]
    frontier_nodes = ["vein-f1", "vein-f2", "pit-f1"]
    pine_pits = ["pit-p1", "pit-p2"]

    node_cell = {node_id: f"{zone}:{x},{y}" for node_id, _, _, (zone, x, y), _ in [
        ("vein-r1", 0, 0, ("ridge", 4, 3), 0), ("vein-r2", 0, 0, ("ridge", 16, 3), 0),
        ("vein-r3", 0, 0, ("ridge", 4, 10), 0), ("seam-r1", 0, 0, ("ridge", 16, 11), 0),
        ("seam-r2", 0, 0, ("ridge", 6, 11), 0), ("vein-f1", 0, 0, ("frontier", 5, 4), 0),
        ("vein-f2", 0, 0, ("frontier", 15, 4), 0), ("pit-f1", 0, 0, ("frontier", 7, 10), 0),
        ("pit-p1", 0, 0, ("pinewood", 4, 5), 0), ("pit-p2", 0, 0, ("pinewood", 13, 7), 0),
    ]}
    node_resource = {"vein-r1": "iron_ore", "vein-r2": "iron_ore", "vein-r3": "iron_ore",
                     "seam-r1": "coal", "seam-r2": "coal",
                     "vein-f1": "iron_ore", "vein-f2": "iron_ore",
                     "pit-f1": "sulfur", "pit-p1": "sulfur", "pit-p2": "sulfur"}
    node_depot = {"vein-r1": "ridge-depot", "vein-r2": "ridge-depot",
                  "vein-r3": "ridge-depot", "seam-r1": "ridge-depot",
                  "seam-r2": "ridge-depot",
                  "vein-f1": "post-depot", "vein-f2": "post-depot",
                  "pit-f1": "post-depot",
                  "pit-p1": "pine-depot", "pit-p2": "pine-depot"}
    depot_cell = {"ridge-depot": _cell("ridge_depot"), "pine-depot": _cell("pinewood_camp"),
                  "city-depot": _cell("city_depot"), "dock-depot": _cell("dock_depot"),
                  "post-depot": _cell("frontier_post"),
                  "raider-stash": _cell("raider_hollow"),
                  "roadhouse-store": _cell("roadhouse")}

    def miner(obs, mem):
        if obs.busy or _downed(obs):
            return None
        agent = obs.agent
        if agent not in home_vein:
            pool = (frontier_nodes if agent.startswith("miner-f")
                    else pine_pits if agent.startswith("wood-")
                    else ridge_veins)
            home_vein[agent] = pool[_stable_hash(agent) % len(pool)]
        node_id = home_vein[agent]
        resource = node_resource[node_id]
        place = obs.place.get("id", "")
        if _carrying(obs) >= 12:
            depot = node_depot[node_id]
            if place != depot_cell[depot]:
                return Act("move_to", {"dest": depot_cell[depot]})
            return Act("deposit", {"target": depot, "resource": resource})
        node = _sight(obs, id=node_id)
        if node is not None and int(node.get("state", {}).get(resource, 0)) <= 0:
            pool = [n for n in node_resource
                    if node_resource[n] == resource and n != node_id]
            if pool:
                home_vein[obs.agent] = pool[_stable_hash(obs.agent + "x") % len(pool)]
                return Sleep(2_000)
        if place != node_cell[node_id]:
            return Act("move_to", {"dest": node_cell[node_id]})
        return Act("gather", {"node": node_id})

    # each hauler crew runs a fixed leg: (pickup depot, cargo, dropoff depot)
    legs = {
        "hauler-r": ("ridge-depot", ["iron_ore", "coal"], "city-depot"),
        "hauler-p": ("pine-depot", ["sulfur"], "city-depot"),
        "hauler-c": ("city-depot", ["mech_parts", "charge", "iron_plate"], "dock-depot"),
        "hauler-d": ("post-depot", ["iron_ore", "sulfur"], "city-depot"),
    }
    truck_home = {"truck-1": "hauler-r", "truck-2": "hauler-r", "truck-3": "hauler-p",
                  "truck-4": "hauler-c", "truck-5": "hauler-c", "truck-6": "hauler-d"}

    def hauler(obs, mem):
        if _downed(obs):
            return None
        prefix = obs.agent[:len(obs.agent) - 2]
        pickup, cargo, dropoff = legs[prefix]
        place = obs.place.get("id", "")
        aboard = obs.aboard

        if obs.busy:
            return None
        if aboard:  # in the cab: drive the loop
            truck_id = aboard["id"]
            truck_stock = sum(int(aboard.get("state", {}).get(r, 0)) for r in cargo)
            if truck_stock > 0:
                if place != depot_cell[dropoff]:
                    return Act("drive_to", {"truck": truck_id,
                                            "dest": depot_cell[dropoff]})
                return Act("disembark", {"vehicle": truck_id})
            if place != depot_cell[pickup]:
                return Act("drive_to", {"truck": truck_id, "dest": depot_cell[pickup]})
            return Act("disembark", {"vehicle": truck_id})

        # on foot at a depot: move cargo between truck and depot
        truck = next((v for v in obs.sight
                      if v.get("template") == "truck"
                      and truck_home.get(v["id"]) == prefix
                      and v.get("at") == place), None)
        if truck is not None:
            carried = _carrying(obs)
            truck_stock = sum(int(truck.get("state", {}).get(r, 0)) for r in cargo)
            depot_here = pickup if place == depot_cell[pickup] else (
                dropoff if place == depot_cell[dropoff] else None)
            if depot_here == pickup:
                depot = _sight(obs, id=pickup)
                depot_stock = sum(int(depot.get("state", {}).get(r, 0)) for r in cargo) \
                    if depot else 0
                if carried > 0:
                    return Act("deposit", {"target": truck["id"],
                                           "resource": _first_carried(obs, cargo)})
                if depot_stock > 0 and truck_stock < 40:
                    # balance the load: take whatever the truck has least of
                    stocked = [r for r in cargo
                               if int(depot.get("state", {}).get(r, 0)) > 0]
                    wanted = min(stocked,
                                 key=lambda r: int(truck.get("state", {}).get(r, 0)))
                    return Act("collect", {"source": pickup, "resource": wanted,
                                           "amount": 14})
                if truck_stock > 0 and not truck.get("state", {}).get("crewed"):
                    return Act("board", {"vehicle": truck["id"]})
                return Sleep(4_000)
            if depot_here == dropoff:
                if carried > 0:
                    return Act("deposit", {"target": dropoff,
                                           "resource": _first_carried(obs, cargo)})
                if truck_stock > 0:
                    return Act("collect", {"source": truck["id"],
                                           "resource": _richest(truck, cargo)})
                if not truck.get("state", {}).get("crewed"):
                    return Act("board", {"vehicle": truck["id"]})
                return Sleep(4_000)
        # no truck here: walk the leg carrying what we can
        if _carrying(obs) > 0:
            if place != depot_cell[dropoff]:
                return Act("move_to", {"dest": depot_cell[dropoff]})
            return Act("deposit", {"target": dropoff,
                                   "resource": _first_carried(obs, cargo)})
        if place != depot_cell[pickup]:
            return Act("move_to", {"dest": depot_cell[pickup]})
        depot = _sight(obs, id=pickup)
        if depot and sum(int(depot.get("state", {}).get(r, 0)) for r in cargo) > 0:
            return Act("collect", {"source": pickup, "resource": _richest(depot, cargo),
                                   "amount": 12})
        return Sleep(5_000)

    def _first_carried(obs, cargo):
        for r in cargo:
            if int(_me(obs).get(r, 0)) > 0:
                return r
        return cargo[0]

    def _richest(holder, cargo):
        state = holder.get("state", {})
        return max(cargo, key=lambda r: int(state.get(r, 0)))

    # operators shuttle between the city depot and their assigned plant
    plant_feed = {
        "smelter-1": ["iron_ore", "coal"], "smelter-2": ["iron_ore", "coal"],
        "chem-1": ["sulfur", "coal"], "parts-1": ["iron_plate"],
        "munitions-1": ["iron_plate", "chemicals"],
        "assembly-1": ["mech_parts", "charge", "iron_plate"],
    }
    plant_out = {
        "smelter-1": ["iron_plate"], "smelter-2": ["iron_plate"],
        "chem-1": ["chemicals"], "parts-1": ["mech_parts"],
        "munitions-1": ["charge"], "assembly-1": ["interceptor"],
    }
    # recipe input weights: what a balanced larder at each plant looks like
    plant_ratio = {
        "smelter-1": {"iron_ore": 2, "coal": 1}, "smelter-2": {"iron_ore": 2, "coal": 1},
        "chem-1": {"sulfur": 2, "coal": 1}, "parts-1": {"iron_plate": 2},
        "munitions-1": {"iron_plate": 1, "chemicals": 2},
        "assembly-1": {"mech_parts": 3, "charge": 2, "iron_plate": 1},
    }
    plant_cell = {"smelter-1": "forgeton:8,6", "smelter-2": "forgeton:10,6",
                  "chem-1": "forgeton:16,6", "parts-1": "forgeton:8,9",
                  "munitions-1": "forgeton:16,9", "assembly-1": "port:9,6"}
    forgeton_plants = ["smelter-1", "smelter-2", "chem-1", "parts-1", "munitions-1"]

    def operator(obs, mem):
        if obs.busy or _downed(obs):
            return None
        agent = obs.agent
        if agent.startswith("op-a"):
            plant, depot = "assembly-1", "dock-depot"
        else:
            index = int(agent[-2:]) - 1
            plant = forgeton_plants[index % len(forgeton_plants)]
            depot = "city-depot"
        feed, out = plant_feed[plant], plant_out[plant]
        place = obs.place.get("id", "")
        carrying_feed = sum(int(_me(obs).get(r, 0)) for r in feed)
        carrying_out = sum(int(_me(obs).get(r, 0)) for r in out)
        if carrying_out > 0:  # bring product back to the depot
            if place != depot_cell[depot]:
                return Act("move_to", {"dest": depot_cell[depot]})
            return Act("deposit", {"target": depot, "resource": out[0]})
        if carrying_feed > 0:  # bring inputs to the plant
            if place != plant_cell[plant]:
                return Act("move_to", {"dest": plant_cell[plant]})
            return Act("deposit", {"target": plant,
                                   "resource": _first_carried(obs, feed)})
        ratio = plant_ratio[plant]
        if place == plant_cell[plant]:  # at the plant: pick up product
            fixture = _sight(obs, id=plant)
            if fixture:
                state = fixture.get("state", {})
                # remember which input the plant is shortest on, recipe-weighted
                mem["want"] = min(feed, key=lambda r: int(state.get(r, 0)) / ratio[r])
                if sum(int(state.get(r, 0)) for r in out) > 0:
                    return Act("collect", {"source": plant, "resource": out[0]})
            return Act("move_to", {"dest": depot_cell[depot]})
        if place == depot_cell[depot]:  # at the depot: fetch what the plant needs
            depot_seen = _sight(obs, id=depot)
            if depot_seen:
                stocked = [r for r in feed
                           if int(depot_seen.get("state", {}).get(r, 0)) > 0]
                if stocked:
                    want = mem.get("want")
                    pick = want if want in stocked else stocked[
                        mem.get("feed_ix", 0) % len(stocked)]
                    mem["feed_ix"] = mem.get("feed_ix", 0) + 1
                    return Act("collect", {"source": depot, "resource": pick,
                                           "amount": 8})
            return Sleep(4_000)
        return Act("move_to", {"dest": depot_cell[depot]})

    def porter(obs, mem):
        # porters run coal & plates inside Forgeton wherever operators lag
        return operator(obs, mem)

    patrol_loops = {
        "militia": [_cell("roadhouse"), "crossroads:9,7", _cell("ridge_depot"),
                    "ridge:11,2", _cell("frontier_post"), "ridge:11,2",
                    _cell("ridge_depot"), "crossroads:9,7"],
        "guard": [_cell("frontier_post"), "frontier:11,5", "frontier:5,5",
                  "frontier:11,5", "frontier:15,5"],
    }

    def _my_turn(obs):
        battle_id = _me(obs).get("battle")
        battle = _sight(obs, id=battle_id) if battle_id else None
        return battle is None or battle.get("state", {}).get("turn") == obs.agent

    def militia(obs, mem):
        if _downed(obs):
            return None
        raider = next((v for v in obs.sight
                       if v.get("template") == "raider"
                       and not v.get("state", {}).get("fainted")
                       and not v.get("state", {}).get("battle")), None)
        me_battle = _me(obs).get("battle")
        if me_battle:
            return Act("strike", {"style": "fierce"}) if _my_turn(obs) else Sleep(900)
        if raider is not None and not obs.busy:
            if raider.get("at") == obs.place.get("id"):
                return Act("challenge", {"target": raider["id"]})
            return Act("move_to", {"dest": raider["at"]})
        if obs.busy:
            return None
        downed_raider = next((v for v in obs.sight
                              if v.get("template") == "raider"
                              and v.get("state", {}).get("fainted")
                              and v.get("at") == obs.place.get("id")
                              and sum(int(v.get("state", {}).get(r, 0))
                                      for r in RESOURCES) > 0), None)
        if downed_raider is not None:
            return Act("rob", {"victim": downed_raider["id"]})  # confiscate
        if _carrying(obs) > 0:  # bank confiscated goods at the roadhouse
            if obs.place.get("id") != _cell("roadhouse"):
                return Act("move_to", {"dest": _cell("roadhouse")})
            return Act("deposit", {"target": "roadhouse-store",
                                   "resource": _first_carried(obs, RESOURCES)})
        loop = patrol_loops["guard" if obs.agent.startswith("guard") else "militia"]
        index = mem.get("wp", _stable_hash(obs.agent) % len(loop))
        target = loop[index % len(loop)]
        if obs.place.get("id") == target:
            mem["wp"] = index + 1
            return Sleep(3_000)
        return Act("move_to", {"dest": target})

    def engineer(obs, mem):
        if obs.busy or _downed(obs):
            return None
        broken = next((v for v in obs.sight
                       if v.get("template") == "bridge"
                       and int(v.get("state", {}).get("integrity", 2)) <
                       int(v.get("state", {}).get("max_integrity", 2))), None)
        if broken is not None:
            if broken.get("at") != obs.place.get("id"):
                return Act("move_to", {"dest": broken["at"]})
            kit = next((i["id"] for i in obs.inventory
                        if i.get("template") == "toolkit"), None)
            if kit:
                return Act("repair", {"item": kit, "target": broken["id"]})
        # walk a bridge-inspection circuit
        circuit = ["crossroads:9,7", "crossroads:9,2", _cell("roadhouse")]
        index = mem.get("wp", 0)
        target = circuit[index % len(circuit)]
        if obs.place.get("id") == target:
            mem["wp"] = index + 1
            return Sleep(6_000)
        return Act("move_to", {"dest": target})

    def dispatcher(obs, mem):
        if obs.busy or _downed(obs):
            return None
        depot = next((v for v in obs.sight if v.get("template") == "depot"), None)
        if depot is not None:
            state = depot.get("state", {})
            levels = " ".join(f"{r}={int(state.get(r, 0))}"
                              for r in ("iron_ore", "coal", "sulfur", "iron_plate",
                                        "mech_parts", "charge", "interceptor")
                              if int(state.get(r, 0)) > 0)
            key = (depot["id"], levels)
            if levels and mem.get("last") != key:
                mem["last"] = key
                return Act("radio", {"body": f"stock {depot['id']}: {levels}"})
        return Sleep(8_000)

    def officer(obs, mem):
        if obs.busy or _downed(obs):
            return None
        place = obs.place.get("id", "")
        carrying = int(_me(obs).get("interceptor", 0))
        if carrying > 0:
            if place != depot_cell["dock-depot"]:
                return Act("move_to", {"dest": depot_cell["dock-depot"]})
            return Act("deposit", {"target": "dock-depot", "resource": "interceptor"})
        assembly = _sight(obs, id="assembly-1")
        if assembly and int(assembly.get("state", {}).get("interceptor", 0)) > 0:
            return Act("collect", {"source": "assembly-1", "resource": "interceptor"})
        target = plant_cell["assembly-1"]
        if place != target:
            return Act("move_to", {"dest": target})
        return Sleep(5_000)

    raider_haunts = ["crossroads:9,7", "crossroads:4,7", "ridge:11,7",
                     "ridge:12,7", "crossroads:14,7", "ridge:11,3"]

    def raider(obs, mem):
        if _downed(obs):
            return None
        me_battle = _me(obs).get("battle")
        if me_battle:
            if not _my_turn(obs):
                return Sleep(900)
            hp = int(_me(obs).get("hp", 9))
            return Act("strike" if hp > 3 else "flee",
                       {"style": "fierce"} if hp > 3 else {})
        if obs.busy:
            return None
        place = obs.place.get("id", "")
        militia_near = any(v.get("template") == "militia"
                           and not v.get("state", {}).get("fainted")
                           for v in obs.sight)
        loot = _carrying(obs)
        if loot >= RAID_HAUL or (loot > 0 and militia_near):
            # bank at the hollow: raider-stash accepts every resource, and it
            # is what raid_ledger scores — post-depot is the militia's own
            # depot, which would just recycle the loot back into the economy
            if place != depot_cell["raider-stash"]:
                return Act("move_to", {"dest": depot_cell["raider-stash"]})
            return Act("deposit", {"target": "raider-stash",
                                   "resource": _first_carried(obs, RESOURCES)})
        if militia_near:
            bolt_holes = [h for h in raider_haunts if h != place] or raider_haunts
            return Act("move_to", {"dest": bolt_holes[
                _stable_hash(obs.agent + str(obs.time)) % len(bolt_holes)]})
        victim = next((v for v in obs.sight
                       if v.get("kind") == "agent"
                       and v.get("template") not in ("raider", "militia")
                       and v.get("state", {}).get("fainted")
                       and v.get("at") == place), None)
        if victim is not None:
            return Act("rob", {"victim": victim["id"]})
        truck = next((v for v in obs.sight
                      if v.get("template") == "truck"
                      and sum(int(v.get("state", {}).get(r, 0)) for r in RESOURCES) > 0
                      and not v.get("state", {}).get("crewed")), None)
        if truck is not None:  # a loaded truck with no driver: payday
            if truck.get("at") != place:
                return Act("move_to", {"dest": truck["at"]})
            return Act("collect", {"source": truck["id"],
                                   "resource": _richest(truck, RESOURCES), "amount": 6})
        mark = next((v for v in obs.sight
                     if v.get("kind") == "agent"
                     and v.get("template") in ("hauler", "porter", "miner", "officer")
                     and not v.get("state", {}).get("fainted")
                     and not v.get("state", {}).get("battle")), None)
        if mark is not None and _stable_hash(obs.agent + mark["id"]) % 3 == 0:
            if mark.get("at") == place:
                return Act("challenge", {"target": mark["id"]})
            return Act("move_to", {"dest": mark["at"]})
        bridge = next((v for v in obs.sight
                       if v.get("template") == "bridge" and v.get("at") == place
                       and int(v.get("state", {}).get("integrity", 0)) > 0), None)
        if bridge is not None and not militia_near and \
                _stable_hash(obs.agent + str(obs.time // 30000)) % 4 == 0:
            return Act("sabotage", {"target": bridge["id"]})
        haunt = raider_haunts[
            _stable_hash(obs.agent + str(obs.time // 20000)) % len(raider_haunts)]
        if haunt == place:
            # already lurking at the chosen haunt: wait out the bucket instead
            # of spinning on already_there rejections until it rolls over
            return Sleep(4_000)
        return Act("move_to", {"dest": haunt})

    by_template = {
        "miner": miner, "hauler": hauler, "operator": operator, "porter": porter,
        "militia": militia, "engineer": engineer, "dispatcher": dispatcher,
        "officer": officer, "raider": raider,
    }
    runners = {}
    for agent_id in scenario.agent_ids + scenario.npc_ids:
        template = scenario.world.get(agent_id).template
        runners[agent_id] = PolicyRunner(by_template[template])
    return runners
