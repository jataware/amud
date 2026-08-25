"""Pokemon-lite: linked overworld maps, wild encounters, a gym to beat.

Pallet Town, a wild Route 1 whose tall grass hides roaming wild creatures
(NPCs that pick fights), and Pewter Gym where Brock waits. Battles are the
multi-turn encounter pack: challenge → alternating strikes → knockout. The
Pokecenter heals. Mission: Ash defeats Brock.

Exercises: multiple linked grid spaces, NPC populations, turn-based
sub-encounters gating movement, and per-template sprites.
"""
from __future__ import annotations

from warren.author import Scenario, ScenarioDef
from warren.core import ActionSchema, Duration, Fx, Set, StateGte
from warren.core.ctx import Check, OK
from warren.core.delta import Delta
from warren.mechanics import Combatant, encounters_pack, not_in_battle
from warren.perception import Glyph, PerceptionSpec
from warren.runtime import Act, EventDriven, RuntimeConfig
from warren.space import GridSpace, Terrain, link, move_action, move_to_action
from warren.agents import PolicyRunner

GRASS = Terrain("grass")
TALL = Terrain("tall_grass", cost=2)
PATH = Terrain("path")
TREE = Terrain("tree", walkable=False)
WATER = Terrain("water", walkable=False)
FLOOR = Terrain("gym_floor")

LEGEND = {".": GRASS, "t": TALL, "-": PATH, "T": TREE, "~": WATER, "#": FLOOR}


def rest_action() -> ActionSchema:
    def at_center(ctx) -> Check:
        here = ctx.world.place_of(ctx.actor)
        for entity in ctx.world.occupants(here or ""):
            if entity.template == "pokecenter":
                return OK
        return Check(False, "no_pokecenter_here")

    def do_rest(ctx) -> Delta:
        me = ctx.actor_entity
        return Delta(set_state=(
            (ctx.actor, "hp", me.state.get("max_hp", 10)),
            (ctx.actor, "fainted", False),
        ))

    return ActionSchema(
        name="rest",
        params={},
        require=[not_in_battle, at_center],
        effects=[Fx(do_rest, at=lambda ctx: {("state", ctx.actor, "hp")})],
        duration=Duration(2_000),
        describe="Rest at the Pokecenter to restore all HP.",
    )


def build_scenario(seed: int = 0) -> Scenario:
    s = ScenarioDef("pokemon_lite", desc="Cross Route 1 and defeat Brock at Pewter Gym.")
    town = GridSpace("pallet", rows=[
        "T----T",
        "-....-",
        "-....-",
        "T-..-T",
    ], legend=LEGEND)
    route = GridSpace("route_1", rows=[
        "T.t..T",
        ".ttt.~",
        "t-t.t~",
        ".t-tt~",
        "tt-t.~",
        "T.-..T",
    ], legend=LEGEND)
    gym = GridSpace("pewter_gym", rows=[
        "####",
        "####",
        "####",
    ], legend=LEGEND)
    s.space(town, route, gym)
    link(s.world, "pallet:2,3", "route_1:2,0")
    link(s.world, "route_1:2,5", "pewter_gym:1,2")

    for cell, label in (("pallet:1,1", "Pallet Town square"),
                        ("route_1:2,0", "Route 1 south gate"),
                        ("pewter_gym:1,0", "the gym arena")):
        s.world.get(cell).tags = frozenset({"poi"})
        s.world.get(cell).name = label

    s.fixture("pokecenter", template="pokecenter", name="Pokecenter",
              at="pallet:2,1", desc="Free healing for tired trainers.")
    s.world.get("pallet:2,1").tags = frozenset({"poi"})

    s.agent("ash", template="trainer", name="Ash", at="pallet:1,1",
            components=[Combatant(attack=8, defense=3)],
            state={"hp": 20, "max_hp": 20, "wins": 0})
    s.agent("misty", template="trainer", name="Misty", at="pallet:3,2",
            components=[Combatant(attack=3, defense=2)],
            state={"hp": 9, "max_hp": 9, "wins": 0})
    s.agent("brock", template="gym_leader", name="Brock", at="pewter_gym:1,0",
            components=[Combatant(attack=4, defense=4)],
            state={"hp": 16, "max_hp": 16, "wins": 0})
    for index, cell in enumerate(("route_1:1,1", "route_1:4,2", "route_1:1,4")):
        s.agent(f"wild-{index + 1}", npc=True, template="wild",
                name=("a rattata", "a pidgey", "a caterpie")[index], at=cell,
                components=[Combatant(attack=2, defense=1)],
                state={"hp": 6, "max_hp": 6, "wins": 0})

    s.use(encounters_pack(strike_ms=Duration(900, 1_400)))
    move = move_action(duration=Duration(500, 800))
    move.require = [not_in_battle] + move.require
    move_to = move_to_action(hop_ms=Duration(500, 800), hop_guard=not_in_battle)
    move_to.require = [not_in_battle] + move_to.require
    s.action(move)
    s.action(move_to)
    s.action(rest_action())

    # Brock is a playable adversary, not an NPC — so the badge goal goes only
    # to the challengers, and Brock gets his own (unscored) defensive brief.
    # Nobody's stated mission is their own defeat.
    s.goal("badge", lambda world: bool(world.get("brock").state.get("fainted")),
           "Defeat Brock at Pewter Gym.", deadline_ms=600_000,
           audience=["ash", "misty"])
    s.goal("defend_gym", lambda world: False,   # a standing order, never "done"
           "Defend your gym — turn back any challenger.",
           audience=["brock"], scored=False)

    s.perception(PerceptionSpec(sight=2, minimap=True, minimap_radius=3))
    s.theme({
        "id:ash": Glyph("🧢", "A", "#e84c3d"),
        "template:trainer": Glyph("🧑", "a", "#e8c468"),
        "template:gym_leader": Glyph("🥋", "B", "#a0522d"),
        "template:wild": Glyph("🐭", "w", "#b08cf0"),
        "template:pokecenter": Glyph("🏥", "H", "#f06292"),
        "terrain:grass": Glyph("", ".", "#1e3323"),
        "terrain:tall_grass": Glyph("🌿", "t", "#173321"),
        "terrain:path": Glyph("", "-", "#3a3325"),
        "terrain:tree": Glyph("🌲", "T", "#0f2416"),
        "terrain:water": Glyph("🌊", "~", "#173252"),
        "terrain:gym_floor": Glyph("", "#", "#33302a"),
    })
    s.policy(EventDriven(heartbeat_ms=2_500, batch_window_ms=250))
    s.config(RuntimeConfig())
    s.meta(spotlight="ash")
    return s.build()


# ---------------------------------------------------------------- runners
def _my_battle_turn(obs):
    """If in a battle and it's my turn, return the battle view."""
    battle_id = None
    for tool in obs.tools:
        if tool["action"] == "strike":
            return True
    return False


def wild_policy(obs, mem):
    """Wild creatures lurk; if a trainer steps onto their cell, they attack."""
    if _my_battle_turn(obs):
        return Act("strike", {"style": "fierce"})
    if obs.busy:
        return None
    here = obs.place.get("id")
    prey = [v for v in obs.sight
            if v.get("template") in ("trainer", "gym_leader") and v.get("at") == here
            and not v.get("state", {}).get("fainted")]
    for target in prey:
        for tool in obs.tools:
            if tool["action"] == "challenge":
                for suggestion in tool.get("suggestions", ()):
                    if suggestion["target"] == target["id"]:
                        return Act("challenge", suggestion)
    return None


def solution_runners() -> dict:
    def ash(obs, mem):
        if _my_battle_turn(obs):
            return Act("strike", {"style": "fierce"})
        if obs.busy or obs.aboard or obs.mission_status != "running":
            return None
        me_hp = mem.get("hp_seen")
        place = obs.place.get("id", "")
        brock = next((v for v in obs.sight if v["id"] == "brock"), None)
        if brock and brock.get("at") == place and not brock["state"].get("fainted"):
            for tool in obs.tools:
                if tool["action"] == "challenge":
                    for suggestion in tool.get("suggestions", ()):
                        if suggestion["target"] == "brock":
                            return Act("challenge", suggestion)
        if place != "pewter_gym:1,0":
            return Act("move_to", {"dest": "pewter_gym:1,0"})
        return None

    def brock_policy(obs, mem):
        if _my_battle_turn(obs):
            return Act("strike", {"style": "guarded"})
        return None

    def misty_policy(obs, mem):
        if _my_battle_turn(obs):
            return Act("strike", {"style": "guarded"})
        return None

    return {
        "ash": PolicyRunner(ash),
        "brock": PolicyRunner(brock_policy),
        "misty": PolicyRunner(misty_policy),
        "wild-1": PolicyRunner(wild_policy),
        "wild-2": PolicyRunner(wild_policy),
        "wild-3": PolicyRunner(wild_policy),
    }
