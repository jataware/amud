"""Engine scaling benchmark: how far does pure-Python WARREN go?

Builds a FORGE-shaped synthetic theater — a chain of grid zones with depots,
resource nodes, and radio chatter — populates it with N scripted agents doing
the real hot-path work (macro-movement with pathfinding, gather/deposit
cycles, radio traffic, full observation builds every wake), and measures
wall-clock per simulated minute as N grows.

No LLMs involved: this isolates the engine. In production runs inference
dominates (seconds per decision vs sub-millisecond engine work), so the
engine only needs to stay comfortably ahead of the model-serving pipeline.

    python examples/bench_scale.py            # sweep 100 / 300 / 1000
    python examples/bench_scale.py 5000       # one custom size
"""
from __future__ import annotations

from pathlib import Path
import sys
import time
import zlib

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from warren.author import ScenarioDef
from warren.core import Duration
from warren.mechanics import (
    Radio, ResourceNode, Stockpile, comms_pack, production_pack, resources_pack,
)
from warren.perception import PerceptionSpec
from warren.runtime import Act, EventDriven, RuntimeConfig, Sleep
from warren.runtime.goals import state_at_least
from warren.space import GridSpace, Terrain, link, move_to_action
from warren.agents import PolicyRunner

DIRT = Terrain("dirt", cost=2)
ROAD = Terrain("road", cost=1)
ROCK = Terrain("rock", walkable=False)


def _hash(s: str) -> int:
    return zlib.crc32(s.encode())


def build(n_agents: int, *, zone_w: int = 24, zone_h: int = 16, demo: bool = False):
    """A chain of zones sized to the population: ~50 agents per zone, each
    zone with a mine, a depot, and a road spine — the FORGE shape.

    ``demo=True`` dresses the same world for the viewer: forge skin, forge
    role templates, and a grid arrangement of the zones — so the scale
    benchmark doubles as a watchable 1,000-agent web demo."""
    n_zones = max(2, n_agents // 50)
    name = f"swarm_{n_agents}" if demo else "bench"
    s = ScenarioDef(name, desc=f"{n_agents} agents mining {n_zones} districts "
                    "— the scale benchmark world, live" if demo else
                    f"engine benchmark: {n_agents} agents, {n_zones} zones")
    rows = []
    for y in range(zone_h):
        if y in (0, zone_h - 1):
            rows.append("#" * zone_w)
        elif y == zone_h // 2:
            rows.append("r" * zone_w)
        else:
            rows.append("#" + "." * (zone_w - 2) + "#")
    mid = zone_h // 2
    for z in range(n_zones):
        s.space(GridSpace(f"z{z}", rows=rows, legend={"#": ROCK, ".": DIRT, "r": ROAD}))
    for z in range(n_zones - 1):
        link(s.world, f"z{z}:{zone_w - 1},{mid}", f"z{z + 1}:0,{mid}")

    for z in range(n_zones):
        mine_cell = f"z{z}:3,{mid - 3}"
        depot_cell = f"z{z}:{zone_w - 4},{mid + 3}"
        s.fixture(f"mine-{z}", template="mine", name=f"mine {z}", at=mine_cell,
                  components=[ResourceNode("ore", per_gather=3)],
                  state={"ore": 10_000_000})
        s.fixture(f"depot-{z}", template="depot", name=f"depot {z}", at=depot_cell,
                  components=[Stockpile(("ore",))], state={"ore": 0})
        for cell in (mine_cell, depot_cell):
            s.world.get(cell).tags = frozenset({"poi"})

    # chatters get ZONE-LOCAL radio nets. With one global channel, message
    # volume grows as O(chatters^2) and delivery wakes swamp the run — the
    # global-broadcast anti-pattern; flip `global_net=True` to measure it.
    global_net = False
    worker_t, chatter_t = ("miner", "dispatcher") if demo else ("worker", "chatter")
    for index in range(n_agents):
        zone = index % n_zones
        chatter = index % 10 == 9
        channel = "net" if global_net else f"net-{zone}"
        s.agent(f"a{index:05d}", template=chatter_t if chatter else worker_t,
                name=f"a{index:05d}",
                at=f"z{zone}:{2 + index % (zone_w - 4)},{mid}",
                components=[Radio(channel=channel)] if chatter else [])

    s.entity("scoreboard", "meta", state={"banked": 0})
    if demo:
        s.skin("forge")
        cols = max(1, round((n_zones * 3 / 4) ** 0.5))
        s.meta(space_layout={f"z{z}": [z % cols, z // cols] for z in range(n_zones)})

        def ledger(world, time, rng):
            from warren.core import Delta
            total = sum(int(world.get(f"depot-{z}").state.get("ore", 0))
                        for z in range(n_zones))
            if total != int(world.get("scoreboard").state.get("banked", 0)):
                return Delta(set_state=(("scoreboard", "banked", total),))
            return None

        from warren.runtime import Process
        s.process(Process("ledger", every_ms=8_000, fn=ledger))
    s.use(production_pack(gather_ms=Duration(1_200, 1_800)),
          resources_pack(["ore"], transfer_ms=Duration(500, 800)),
          comms_pack(say=True, radio=True))
    s.action(move_to_action(hop_ms=Duration(650, 950)))
    if demo:
        s.goal("bank", state_at_least("scoreboard", "banked", n_agents * 20),
               f"Bank {n_agents * 20:,} ore across the district depots.")
    else:
        s.goal("busywork", state_at_least("scoreboard", "banked", 10**9), "never done")
    s.perception(PerceptionSpec(sight=3, minimap=True, minimap_radius=3))
    s.policy(EventDriven(heartbeat_ms=6_000, batch_window_ms=400))
    s.config(RuntimeConfig(latencies={"local": Duration(150, 400),
                                      "radio": Duration(800, 1_400)}))
    return s.build(), n_zones


def runners_for(scenario, n_zones, zone_w=24, zone_h=16):
    mid = zone_h // 2

    def worker(obs, mem):
        if obs.busy:
            return None
        zone = int(obs.agent[1:]) % n_zones
        carrying = int(obs.you.get("state", {}).get("ore", 0))
        place = obs.place.get("id", "")
        if carrying >= 9:
            target = f"z{zone}:{zone_w - 4},{mid + 3}"
            if place != target:
                return Act("move_to", {"dest": target})
            return Act("deposit", {"target": f"depot-{zone}", "resource": "ore"})
        target = f"z{zone}:3,{mid - 3}"
        if place != target:
            return Act("move_to", {"dest": target})
        return Act("gather", {"node": f"mine-{zone}"})

    def chatter(obs, mem):
        if obs.busy:
            return None
        n = mem.get("n", 0)
        mem["n"] = n + 1
        if n % 3 == 2:  # roam to a neighboring zone now and then
            zone = (int(obs.agent[1:]) + n) % n_zones
            return Act("move_to", {"dest": f"z{zone}:{zone_w - 4},{mid + 3}"})
        return Act("radio", {"body": f"status check {n} from {obs.agent}"})

    out = {}
    for agent_id in scenario.agent_ids:
        template = scenario.world.get(agent_id).template
        out[agent_id] = PolicyRunner(
            chatter if template in ("chatter", "dispatcher") else worker)
    return out


def bench(n_agents: int, sim_minutes: float = 2.0) -> dict:
    build_t0 = time.perf_counter()
    scenario, n_zones = build(n_agents)
    sim = scenario.simulation(seed=1, runners=runners_for(scenario, n_zones))
    build_s = time.perf_counter() - build_t0
    t0 = time.perf_counter()
    sim.run(until_ms=int(sim_minutes * 60_000))
    wall = time.perf_counter() - t0
    wakes = sim.telemetry.get("wakes", 0)
    events = sum(sim.telemetry.get(k, 0) for k in
                 ("accepted", "rejected", "noops", "progress_steps"))
    return {
        "agents": n_agents, "zones": n_zones, "places": len(
            [e for e in scenario.world.by_kind("place")]),
        "build_s": round(build_s, 2),
        "wall_s": round(wall, 2),
        "sim_minutes": sim_minutes,
        "x_realtime": round(sim_minutes * 60 / wall, 1),
        "wakes": wakes, "events": events,
        "wakes_per_s": round(wakes / wall),
        "events_per_s": round(events / wall),
        "ms_per_agent_sim_min": round(1000 * wall / (n_agents * sim_minutes), 2),
    }


if __name__ == "__main__":
    sizes = [int(v) for v in sys.argv[1:]] or [100, 300, 1000]
    print(f"{'agents':>7} {'zones':>6} {'places':>7} {'build_s':>8} {'wall_s':>7} "
          f"{'x_rt':>6} {'wakes/s':>8} {'events/s':>9} {'ms/agent-min':>13}")
    for n in sizes:
        r = bench(n)
        print(f"{r['agents']:>7} {r['zones']:>6} {r['places']:>7} {r['build_s']:>8} "
              f"{r['wall_s']:>7} {r['x_realtime']:>6} {r['wakes_per_s']:>8} "
              f"{r['events_per_s']:>9} {r['ms_per_agent_sim_min']:>13}")
