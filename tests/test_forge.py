"""FORGE: the six-zone industrial-base scenario."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scenarios.forge import build_scenario, solution_runners


def test_world_builds_and_connects():
    sc = build_scenario()
    from warren.space.path import find_path, reachable
    world = sc.world
    # every POI is reachable from every other (the theater is one component)
    pois = [e.id for e in world.by_kind("place") if e.has_tag("poi")]
    assert len(pois) >= 12
    src = "ridge:8,7"
    for poi in pois:
        assert reachable(world, src, poi), f"{poi} unreachable from mining camp"
    # a cross-theater path exists: frontier ore to the port dock
    path = find_path(world, "frontier:5,4", "port:11,6")
    assert path is not None and len(path) > 40


def test_solution_ships_the_quota():
    sc = build_scenario()
    sim = sc.simulation(seed=3, runners=solution_runners(sc))
    status = sim.run(until_ms=900_000)
    board = sim.world.get("scoreboard").state
    assert status == "completed", board
    assert board["delivered"] >= 8


def test_trucks_drive_and_raiders_raid():
    sc = build_scenario()
    sim = sc.simulation(seed=3, runners=solution_runners(sc))
    drives = []
    fights = []
    sim.on_event(lambda ev: (drives.append(ev) if ev.action == "drive_to"
                             and ev.status == "accepted" else None,
                             fights.append(ev) if ev.action == "challenge"
                             and ev.status == "accepted" else None))
    sim.run(until_ms=240_000)
    assert drives, "no truck ever drove"
    assert fights, "no battle ever started"
    # a truck physically moved between zones at some point
    spaces = {sim.world.place_of(f"truck-{i}") for i in range(1, 7)
              if sim.world.maybe(f"truck-{i}") is not None}
    assert len({s.split(":")[0] for s in spaces if s}) >= 2


def test_raiders_bank_loot_at_their_stash_and_it_scores():
    """Regression: raiders banked loot at post-depot — the militia outpost's
    own depot, which hauler-d promptly recycled back into the economy — while
    raid_ledger scored raider-stash, which was never touched. Loot must land
    in the stash (which accepts every lootable kind, including coal/plates
    that post-depot rejects) and show up as scoreboard.stolen."""
    from warren.core import Delta, Relation

    sc = build_scenario()
    sim = sc.simulation(seed=3, runners=solution_runners(sc))
    # a raider comes home heavy with kinds the frontier post would reject,
    # standing at the hollow (out of militia reach) ready to bank
    raider = sim.world.get("raider-01")
    raider.state["coal"] = 8
    raider.state["iron_plate"] = 8
    here = sim.world.place_of("raider-01")
    sim.world.apply(Delta(del_rel=(("raider-01", "at", here),),
                          add_rel=(Relation("raider-01", "at", "frontier:3,11"),)))
    sim.run(until_ms=60_000)
    stash = sim.world.get("raider-stash").state
    assert sum(int(stash.get(r, 0)) for r in stash) > 0, "stash never fed"
    assert sim.world.get("scoreboard").state["stolen"] > 0
    rejections = [e for e in sim.engine.events
                  if e.actor.startswith("raider-") and e.status == "rejected"
                  and e.reason.startswith("not_accepted_here")]
    assert rejections == [], "the stash must accept everything raiders loot"


def test_sabotage_closes_and_repair_reopens():
    sc = build_scenario()
    world = sc.world
    from warren.mechanics.damage import blocks_delta
    bridge = world.get("bridge-main")
    cell = world.place_of("bridge-main")
    east = f"crossroads:{int(cell.split(':')[1].split(',')[0]) + 1},7"
    assert world.relation(cell, "route", east).state.get("open", True)
    bridge.state["integrity"] = 0
    world.apply(blocks_delta(world, "bridge-main"))
    assert not world.relation(cell, "route", east).state.get("open", True)
    # the deck itself stays reachable from the west bank for repair crews
    from warren.space.path import reachable
    assert reachable(world, "crossroads:7,7", cell)
    bridge.state["integrity"] = 2
    world.apply(blocks_delta(world, "bridge-main"))
    assert world.relation(cell, "route", east).state.get("open", True)
