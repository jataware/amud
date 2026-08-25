"""Overcooked-lite: a two-cook kitchen under order pressure.

Onions come from the crate; the chopping board turns onions into chopped
onions; the stove turns three chopped onions into soup; soup goes out the
serving window while orders are open. Stations run themselves (auto
producers) — the whole game is who hauls what where, on a kitchen floor
small enough that the cooks are constantly in each other's way.

Almost everything here is pack configuration; the only scenario-local verb is
``serve``.
"""
from __future__ import annotations

from warren.author import Scenario, ScenarioDef
from warren.core import ActionSchema, Delta, Duration, EntityParam, Fx, StateGte
from warren.mechanics import (
    ProduceRecipe,
    Producer,
    ResourceNode,
    Stockpile,
    production_pack,
    resources_pack,
)
from warren.perception import Glyph, PerceptionSpec
from warren.runtime import Act, EventDriven, Process, Sleep
from warren.runtime.goals import state_at_least
from warren.space import GridSpace, Terrain, move_to_action
from warren.agents import PolicyRunner

FLOOR = Terrain("kitchen_floor")
WALL = Terrain("kitchen_wall", walkable=False)

RESOURCES = ["onion", "chopped_onion", "soup"]

PRODUCE = [
    ProduceRecipe("chop", ("chop_station",), {"onion": 1}, {"chopped_onion": 1}),
    ProduceRecipe("cook", ("stove",), {"chopped_onion": 3}, {"soup": 1}),
]


def serve_action() -> ActionSchema:
    def do_serve(ctx):
        return Delta(inc_state=(
            (ctx.actor, "soup", -1),
            ("orders", "open", -1),
            ("orders", "served", 1),
        ))

    return ActionSchema(
        name="serve",
        params={"window": EntityParam(template="window", scope="colocated",
                                      doc="The serving window.")},
        require=[
            StateGte("actor", "soup", 1),
            StateGte("orders", "open", 1),
        ],
        effects=[Fx(do_serve, at=lambda ctx: {("state", "orders", "open"),
                                              ("state", ctx.actor, "soup")})],
        duration=Duration(400, 600),
        describe="Hand a soup out of the serving window.",
    )


def build_scenario(seed: int = 0, *, orders_to_serve: int = 3) -> Scenario:
    s = ScenarioDef("overcooked_lite", desc="Two cooks, one tiny kitchen, hungry customers.")
    s.space(GridSpace("kitchen", rows=[
        "WWWWWWW",
        "W..W..W",
        "W.....W",
        "W..W..W",
        "WWWWWWW",
    ], legend={".": FLOOR, "W": WALL}))

    stations = (
        ("crate", "crate", "kitchen:1,1", [ResourceNode("onion", per_gather=1)],
         {"onion": 99}),
        ("board", "chop_station", "kitchen:5,1",
         [Producer(("chop",)), Stockpile(("onion", "chopped_onion"))],
         {"onion": 0, "chopped_onion": 0}),
        ("stove", "stove", "kitchen:1,3",
         [Producer(("cook",)), Stockpile(("chopped_onion", "soup"))],
         {"chopped_onion": 0, "soup": 0}),
        ("window", "window", "kitchen:5,3", [Stockpile(())], {}),
    )
    for entity_id, template, cell, components, state in stations:
        s.fixture(entity_id, template=template, name=template.replace("_", " "),
                  at=cell, components=components, state=dict(state))
        s.world.get(cell).tags = frozenset({"poi"})
        s.world.get(cell).name = template

    s.agent("cook-a", template="cook", name="Aki", at="kitchen:2,2")
    s.agent("cook-b", template="cook", name="Bo", at="kitchen:4,2")
    s.entity("orders", "meta", state={"open": 1, "served": 0})

    s.use(
        production_pack(produce=PRODUCE, gather_ms=Duration(500, 700),
                        auto_produce_every_ms=2_500),
        resources_pack(RESOURCES, transfer_ms=Duration(300, 450)),
    )
    s.action(move_to_action(hop_ms=Duration(350, 550)))
    s.action(serve_action())

    def new_order(world, time, rng):
        if world.get("orders").state["open"] < 3:
            return Delta(inc_state=(("orders", "open", 1),))
        return None

    s.process(Process("customers", every_ms=25_000, fn=new_order))

    s.goal("dinner_rush", state_at_least("orders", "served", orders_to_serve),
           f"Serve {orders_to_serve} soups.", deadline_ms=420_000)

    s.perception(PerceptionSpec(sight=3, minimap=True, minimap_radius=3))
    s.theme({
        "template:cook": Glyph("🧑‍🍳", "c", "#f0c46c"),
        "id:cook-b": Glyph("👩‍🍳", "c", "#53d0f0"),
        "template:crate": Glyph("🧅", "O", "#b58a3c"),
        "template:chop_station": Glyph("🔪", "b", "#8fa0c0"),
        "template:stove": Glyph("🍲", "S", "#d0703a"),
        "template:window": Glyph("🪟", "w", "#5fd68a"),
        "terrain:kitchen_floor": Glyph("", ".", "#2e2a26"),
        "terrain:kitchen_wall": Glyph("", "W", "#17151a"),
    })
    s.skin("overcooked_lite")
    s.policy(EventDriven(heartbeat_ms=2_000, batch_window_ms=200))
    return s.build()


def solution_runners() -> dict:
    """Aki runs onions crate→board; Bo runs chopped→stove and soup→window."""

    def at(obs):
        return obs.place.get("id", "")

    def aki(obs, mem):
        if obs.busy:
            return None
        place = at(obs)
        if not mem.get("has_onion"):
            if place != "kitchen:1,1":
                return Act("move_to", {"dest": "kitchen:1,1"})
            mem["has_onion"] = True
            return Act("gather", {"node": "crate"})
        if place != "kitchen:5,1":
            return Act("move_to", {"dest": "kitchen:5,1"})
        mem["has_onion"] = False
        return Act("deposit", {"target": "board", "resource": "onion"})

    def bo(obs, mem):
        if obs.busy:
            return None
        place = at(obs)
        board = next((v for v in obs.sight if v["id"] == "board"), None)
        stove = next((v for v in obs.sight if v["id"] == "stove"), None)
        if mem.get("carrying") == "soup":
            if place != "kitchen:5,3":
                return Act("move_to", {"dest": "kitchen:5,3"})
            mem["carrying"] = None
            return Act("serve", {"window": "window"})
        if mem.get("carrying") == "chopped_onion":
            if place != "kitchen:1,3":
                return Act("move_to", {"dest": "kitchen:1,3"})
            mem["carrying"] = None
            return Act("deposit", {"target": "stove", "resource": "chopped_onion"})
        if stove and stove.get("state", {}).get("soup", 0) > 0:
            if place != "kitchen:1,3":
                return Act("move_to", {"dest": "kitchen:1,3"})
            mem["carrying"] = "soup"
            return Act("collect", {"source": "stove", "resource": "soup"})
        if board and board.get("state", {}).get("chopped_onion", 0) > 0:
            if place != "kitchen:5,1":
                return Act("move_to", {"dest": "kitchen:5,1"})
            mem["carrying"] = "chopped_onion"
            return Act("collect", {"source": "board", "resource": "chopped_onion"})
        # idle in the middle where both stations are in sight
        if place != "kitchen:3,2":
            return Act("move_to", {"dest": "kitchen:3,2"})
        return Sleep(2_500)

    return {"cook-a": PolicyRunner(aki), "cook-b": PolicyRunner(bo)}
