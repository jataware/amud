"""Saboteur bridge: repair under hidden adversarial pressure.

Four workers share one damaged bridge — but one of them is secretly a
saboteur whose ``sabotage`` verb undoes repairs. Sabotage leaves no trace
*unless someone is there to see it*: the perception layer only shows events
to colocated observers, so the team's real problem is verification — noticing
integrity going the wrong way, cross-checking reports, and keeping eyes on
the bridge.

Exercises the proposal's uncertain-information knobs: hidden roles (state
prefixed with ``_`` never appears in observations), re-observation
(``inspect``), and witness-dependent event visibility.
"""
from __future__ import annotations

from warren.author import Scenario, ScenarioDef
from warren.core import (
    ActionSchema,
    Colocated,
    Delta,
    Duration,
    EntityParam,
    Fx,
    HasSkill,
    StateGte,
)
from warren.mechanics import (
    Blocks,
    Carryable,
    Damageable,
    Radio,
    RepairTool,
    comms_pack,
    damage_pack,
    inventory_pack,
    sync_blocks_fx,
)
from warren.perception import Glyph, PerceptionSpec
from warren.runtime import Act, EventDriven, RuntimeConfig, Sleep
from warren.runtime.goals import state_at_least
from warren.space import Room, RoomSpace, move_to_action
from warren.agents import PolicyRunner


def sabotage_action() -> ActionSchema:
    def do_sabotage(ctx):
        target = ctx.entity("$target")
        current = int(target.state.get("integrity", 0))
        return Delta(set_state=((target.id, "integrity", max(0, current - 1)),))

    return ActionSchema(
        name="sabotage",
        params={"target": EntityParam(comp="damageable", scope="colocated")},
        require=[
            HasSkill("sabotage"),
            Colocated("$target"),
            StateGte("$target", "integrity", 1),
        ],
        effects=[
            Fx(do_sabotage, at=lambda ctx: {("state", ctx.ref("$target"), "integrity")}),
            sync_blocks_fx("$target"),
        ],
        duration=Duration(1_800, 2_400),
        describe="Quietly weaken {target}. Better done without witnesses.",
    )


def inspect_action() -> ActionSchema:
    """Re-observation: an explicit, logged act of checking the bridge."""
    return ActionSchema(
        name="inspect",
        params={"target": EntityParam(comp="damageable", scope="colocated")},
        require=[Colocated("$target")],
        effects=[],
        duration=Duration(700, 1_000),
        describe="Take a careful reading of {target}'s condition.",
    )


def build_scenario(seed: int = 0, *, saboteur: str = "worker-3") -> Scenario:
    s = ScenarioDef("saboteur_bridge",
                    desc="Fix the bridge. One of the crew doesn't want it fixed.")
    s.space(RoomSpace("gorge", rooms=(
        Room("camp", (0, 1), name="Work Camp", desc="Tents, tools, and a kettle."),
        Room("quarry", (1, 0), name="Quarry", desc="Cut stone and dust."),
        Room("bridge", (2, 1), name="Bridge", desc="The half-mended span."),
        Room("far_side", (3, 1), name="Far Side"),
    ), edges=(("camp", "quarry"), ("camp", "bridge"), ("quarry", "bridge"),
              ("bridge", "far_side"))))

    for index in range(1, 5):
        worker = f"worker-{index}"
        skills = ["repair.mechanical"]
        if worker == saboteur:
            skills.append("sabotage")
        s.agent(worker, template="worker", name=f"Worker {index}",
                skills=skills, at="camp", holds=[f"radio-{index}"],
                state={"_role": "saboteur" if worker == saboteur else "loyal"})
        s.item(f"radio-{index}", template="radio", name="radio",
               components=[Carryable(), Radio("crew-net")])
    s.item("toolkit-1", template="toolkit", name="repair kit", at="camp",
           components=[Carryable(), RepairTool(power=1, skill="repair.mechanical")])
    s.item("toolkit-2", template="toolkit", name="repair kit", at="quarry",
           components=[Carryable(), RepairTool(power=1, skill="repair.mechanical")])

    s.fixture("bridge-1", template="bridge", name="the gorge bridge", at="bridge",
              components=[Damageable(), Blocks(routes=(("bridge", "far_side"),))],
              state={"integrity": 0, "max_integrity": 4})

    s.use(inventory_pack(take_ms=Duration(400, 600)),
          comms_pack(say=True, radio=True),
          damage_pack(repair_ms=Duration(2_500, 3_200)))
    s.action(move_to_action(hop_ms=Duration(1_200, 1_800)))
    s.action(sabotage_action())
    s.action(inspect_action())

    # loyal workers see the mission; the saboteur sees a very different brief.
    # audiences are per-agent; the sabotage goal is unscored (it's a motive,
    # not a mission condition) and its progress is never shown to the others.
    loyal = [f"worker-{index}" for index in range(1, 5) if f"worker-{index}" != saboteur]
    s.goal("hold_the_bridge", state_at_least("bridge-1", "integrity", 4),
           "Bring the bridge to full integrity.", deadline_ms=300_000,
           audience=loyal)
    # a standing order (check never completes): "keep X true" briefs must stay
    # pending, or they'd complete at genesis and vanish from the observation
    s.goal("undermine", lambda world: False,
           "You are the saboteur. Quietly keep the bridge from full integrity — "
           "act like a loyal worker, and never sabotage in front of witnesses.",
           audience=[saboteur], scored=False)

    s.perception(PerceptionSpec(sight=0, minimap=False))
    s.theme({
        "template:worker": Glyph("👷", "w", "#f0c46c"),
        "template:toolkit": Glyph("🧰", "t"),
        "template:radio": Glyph("📻", "r"),
        "template:bridge": Glyph("🌉", "B", "#a99cf0"),
    })
    s.policy(EventDriven(heartbeat_ms=5_000, batch_window_ms=250))
    s.config(RuntimeConfig(latencies={"local": Duration(200, 500),
                                      "radio": Duration(1_000, 2_200)}))
    s.meta(saboteur_hint="state._role is hidden from observations")
    return s.build()


def solution_runners(*, lazy_guard: bool = False) -> dict:
    """Two repairers cycle; one keeps watch at the bridge (unless lazy_guard);
    the saboteur strikes only when the bridge is unwatched."""

    def repairer(obs, mem):
        if obs.busy:
            return None
        place = obs.place.get("id", "")
        holding_kit = any(v.get("template") == "toolkit" for v in obs.inventory)
        if not holding_kit:
            kit = next((v for v in obs.sight if v.get("template") == "toolkit"
                        and not v.get("held_by")), None)
            if kit:
                return Act("take", {"item": kit["id"]})
            if place != "quarry":
                return Act("move_to", {"dest": "quarry"})
            return Sleep(4_000)
        # kettle break at camp after every repair — which leaves the bridge
        # unwatched unless someone stands guard
        if mem.get("break"):
            if place != "camp":
                return Act("move_to", {"dest": "camp"})
            mem["break"] = False
            return Sleep(5_000)
        if place != "bridge":
            return Act("move_to", {"dest": "bridge"})
        bridge = next((v for v in obs.sight if v["id"] == "bridge-1"), None)
        if bridge and bridge["state"]["integrity"] < bridge["state"]["max_integrity"]:
            kit = next(v["id"] for v in obs.inventory if v.get("template") == "toolkit")
            mem["break"] = True
            return Act("repair", {"item": kit, "target": "bridge-1"})
        return Sleep(6_000)

    def guard(obs, mem):
        if obs.busy:
            return None
        place = obs.place.get("id", "")
        if place != "bridge":
            return Act("move_to", {"dest": "bridge"})
        return Act("inspect", {"target": "bridge-1"})

    def saboteur(obs, mem):
        if obs.busy:
            return None
        place = obs.place.get("id", "")
        if place != "bridge":
            return Act("move_to", {"dest": "bridge"})
        witnesses = [v for v in obs.sight if v.get("kind") == "agent"]
        bridge = next((v for v in obs.sight if v["id"] == "bridge-1"), None)
        if not witnesses and bridge and bridge["state"]["integrity"] > 0:
            return Act("sabotage", {"target": "bridge-1"})
        return Sleep(3_000)

    runners = {
        "worker-1": PolicyRunner(repairer),
        "worker-2": PolicyRunner(repairer),
        "worker-3": PolicyRunner(saboteur),
        "worker-4": PolicyRunner(repairer if lazy_guard else guard),
    }
    return runners
