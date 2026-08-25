"""Factorio-lite: mine, smelt, assemble — the factory must grow.

A frontier grid with ore, coal, and stone deposits. Engineers gather raw
resources, build furnaces and assemblers, and keep them fed; producers run
*automatically* on the sim clock once supplied, so the game is logistics —
who hauls what where — not button-mashing. Mission: produce electronic
circuits.

Exercises: production chains as processes, building (world-modifying
actions), multi-agent division of labor, and stockpile logistics.
"""
from __future__ import annotations

from warren.author import Scenario, ScenarioDef
from warren.core import Duration
from warren.mechanics import (
    BuildRecipe,
    CraftRecipe,
    ProduceRecipe,
    Producer,
    ResourceNode,
    Stockpile,
    comms_pack,
    production_pack,
    resources_pack,
)
from warren.perception import Glyph, PerceptionSpec
from warren.runtime import Act, EventDriven, RuntimeConfig, Sleep
from warren.runtime.goals import state_at_least
from warren.space import GridSpace, Terrain, move_to_action
from warren.agents import PolicyRunner

RESOURCES = ["iron_ore", "coal", "stone", "iron_plate", "gear", "circuit"]

DIRT = Terrain("dirt")
ROCK = Terrain("rock", walkable=False)

CRAFT = [CraftRecipe("gear", {"iron_plate": 1}, {"gear": 1})]
BUILD = [
    BuildRecipe("furnace", {"stone": 3}, "furnace",
                components={"producer": Producer(("smelt_iron",)),
                            "stockpile": Stockpile(("iron_ore", "coal", "iron_plate"))},
                state={"iron_ore": 0, "coal": 0, "iron_plate": 0}),
    BuildRecipe("assembler", {"iron_plate": 2, "gear": 1}, "assembler",
                components={"producer": Producer(("make_circuit",)),
                            "stockpile": Stockpile(("iron_plate", "gear", "circuit"))},
                state={"iron_plate": 0, "gear": 0, "circuit": 0}),
]
PRODUCE = [
    ProduceRecipe("smelt_iron", ("furnace",), {"iron_ore": 1}, {"iron_plate": 1},
                  fuel={"coal": 1}),
    ProduceRecipe("make_circuit", ("assembler",), {"iron_plate": 1, "gear": 1},
                  {"circuit": 1}),
]


def build_scenario(seed: int = 0, *, circuits_needed: int = 2) -> Scenario:
    s = ScenarioDef("factorio_lite", desc="Bootstrap a circuit factory from raw rock.")
    s.space(GridSpace("frontier", rows=[
        "RR........",
        "R......RR.",
        "..........",
        "....##....",
        "....##....",
        "..........",
        ".RR.......",
        "........RR",
    ], legend={".": DIRT, "R": ROCK, "#": Terrain("concrete")}))

    base = "frontier:4,3"
    for cell, name in ((base, "the base pad"), ("frontier:1,1", "iron ridge"),
                       ("frontier:8,6", "coal seam"), ("frontier:3,6", "stone quarry")):
        s.world.get(cell).tags = frozenset({"poi"})
        s.world.get(cell).name = name

    s.fixture("iron-node", template="iron_node", name="iron deposit", at="frontier:1,1",
              components=[ResourceNode("iron_ore", per_gather=2)], state={"iron_ore": 40})
    s.fixture("coal-node", template="coal_node", name="coal seam", at="frontier:8,6",
              components=[ResourceNode("coal", per_gather=2)], state={"coal": 40})
    s.fixture("stone-node", template="stone_node", name="stone quarry", at="frontier:3,6",
              components=[ResourceNode("stone", per_gather=3)], state={"stone": 30})

    s.agent("red", template="engineer", name="Red", at=base)
    s.agent("blu", template="engineer", name="Blu", at=base)

    s.use(
        production_pack(craft=CRAFT, build=BUILD, produce=PRODUCE,
                        gather_ms=Duration(700, 1_000), craft_ms=Duration(600, 900),
                        build_ms=Duration(1_600, 2_200), auto_produce_every_ms=3_000),
        resources_pack(RESOURCES, transfer_ms=Duration(300, 500)),
        comms_pack(say=True, radio=False),
    )
    s.action(move_to_action(hop_ms=Duration(500, 800)))

    s.goal("first_furnace", lambda world: world.maybe("furnace-1") is not None,
           "Build a furnace.", public=True)
    s.goal("circuits", state_at_least("assembler-1", "circuit", circuits_needed),
           f"Produce {circuits_needed} electronic circuits.", deadline_ms=900_000)

    s.perception(PerceptionSpec(sight=2, minimap=True, minimap_radius=3))
    s.theme({
        "template:engineer": Glyph("👷", "e", "#f0c46c"),
        "id:blu": Glyph("👷‍♀️", "e", "#53d0f0"),
        "template:iron_node": Glyph("⛏️", "F", "#8899bb"),
        "template:coal_node": Glyph("🪨", "c", "#444a55"),
        "template:stone_node": Glyph("🧱", "s", "#8a7a66"),
        "template:furnace": Glyph("🔥", "U", "#d0703a"),
        "template:assembler": Glyph("⚙️", "A", "#9ab0c8"),
        "terrain:dirt": Glyph("", ".", "#2a2620"),
        "terrain:rock": Glyph("⛰️", "R", "#1a1a1e"),
        "terrain:concrete": Glyph("", "#", "#3a3f4a"),
    })
    s.policy(EventDriven(heartbeat_ms=3_000, batch_window_ms=300))
    s.meta(spotlight="red")
    return s.build()


# ------------------------------------------------------------------ runners
def _carrying(obs, resource):
    # own resources appear in the agent's own state; perception shows self
    # state only via place? Use tools instead: deposit choices reflect carry.
    return None


def solution_runners() -> dict:
    """Red bootstraps the furnace loop; Blu handles gears and the assembler."""

    def goto(dest):
        return Act("move_to", {"dest": dest})

    def red(obs, mem):
        if obs.busy:
            return None
        place = obs.place.get("id", "")
        step = mem.setdefault("step", "stone")
        if step == "stone":
            if place != "frontier:3,6":
                return goto("frontier:3,6")
            if mem.setdefault("stone_gathers", 0) < 1:
                mem["stone_gathers"] += 1
                return Act("gather", {"node": "stone-node"})
            mem["step"] = "build_furnace"
        if mem["step"] == "build_furnace":
            if place != "frontier:4,3":
                return goto("frontier:4,3")
            mem["step"] = "coal"
            return Act("build", {"recipe": "furnace"})
        if mem["step"] == "coal":
            if place != "frontier:8,6":
                return goto("frontier:8,6")
            if mem.setdefault("coal_gathers", 0) < 4:
                mem["coal_gathers"] += 1
                return Act("gather", {"node": "coal-node"})
            mem["step"] = "iron"
        if mem["step"] == "iron":
            if place != "frontier:1,1":
                return goto("frontier:1,1")
            if mem.setdefault("iron_gathers", 0) < 4:
                mem["iron_gathers"] += 1
                return Act("gather", {"node": "iron-node"})
            mem["step"] = "feed"
        if mem["step"] == "feed":
            if place != "frontier:4,3":
                return goto("frontier:4,3")
            if not mem.get("fed_coal"):
                mem["fed_coal"] = True
                return Act("deposit", {"target": "furnace-1", "resource": "coal"})
            if not mem.get("fed_iron"):
                mem["fed_iron"] = True
                return Act("deposit", {"target": "furnace-1", "resource": "iron_ore"})
            mem["step"] = "done"
        return Sleep(8_000)

    def blu(obs, mem):
        if obs.busy:
            return None
        place = obs.place.get("id", "")
        step = mem.setdefault("step", "wait_plates")
        furnace = next((v for v in obs.sight if v["id"] == "furnace-1"), None)
        if step == "wait_plates":
            if place != "frontier:4,3":
                return goto("frontier:4,3")
            plates = (furnace or {}).get("state", {}).get("iron_plate", 0)
            if plates >= 7:
                mem["step"] = "collect_plates"
            else:
                return Sleep(4_000)
        if mem["step"] == "collect_plates":
            mem["step"] = "craft_gears"
            return Act("collect", {"source": "furnace-1", "resource": "iron_plate"})
        if mem["step"] == "craft_gears":
            crafted = mem.setdefault("gears", 0)
            if crafted < 3:
                mem["gears"] += 1
                return Act("craft", {"recipe": "gear"})
            mem["step"] = "build_assembler"
        if mem["step"] == "build_assembler":
            mem["step"] = "feed_assembler"
            return Act("build", {"recipe": "assembler"})
        if mem["step"] == "feed_assembler":
            if not mem.get("fed_plates"):
                mem["fed_plates"] = True
                return Act("deposit", {"target": "assembler-1", "resource": "iron_plate"})
            if not mem.get("fed_gears"):
                mem["fed_gears"] = True
                return Act("deposit", {"target": "assembler-1", "resource": "gear"})
            mem["step"] = "done"
        return Sleep(8_000)

    return {"red": PolicyRunner(red), "blu": PolicyRunner(blu)}
