"""Bridge repair: disaster response over a room graph.

A storm knocked out the bridge to the north clinic. The engineer must fetch
the toolbox and repair the bridge; the medic must carry medkits from the
shelter cache to the clinic ward — which is unreachable until the bridge
reopens. Radios coordinate across the map.

The whole scenario is ~120 lines of DSL: spaces, entities, packs, goals.
"""
from __future__ import annotations

from warren.author import Scenario, ScenarioDef
from warren.core import Duration
from warren.mechanics import (
    Blocks,
    Carryable,
    Damageable,
    Radio,
    RepairTool,
    Stockpile,
    comms_pack,
    damage_pack,
    inventory_pack,
    resources_pack,
)
from warren.perception import Glyph, PerceptionSpec
from warren.runtime import Act, EventDriven, RuntimeConfig
from warren.runtime.goals import route_open_between, state_at_least
from warren.space import Room, RoomSpace, move_to_action
from warren.agents import PolicyRunner, ScriptedRunner


def build_scenario(seed: int = 0) -> Scenario:
    s = ScenarioDef("bridge_repair",
                    desc="Repair the storm-damaged bridge and resupply the clinic.")
    s.space(RoomSpace("valley", rooms=(
        Room("repair_camp", (0, 0), name="Repair Camp",
             desc="Utility staging area with tools."),
        Room("shelter", (0, 2), name="Shelter",
             desc="Evacuation shelter with medical supplies."),
        Room("crossroads", (1, 1), name="Crossroads",
             desc="Road junction with patchy radio coverage."),
        Room("south_bank", (2, 1), name="South Bank",
             desc="South bank of the damaged bridge."),
        Room("bridge_deck", (3, 1), name="Bridge Deck",
             desc="The buckled deck of the river bridge."),
        Room("north_bank", (4, 1), name="North Bank",
             desc="North bank, cut off since the storm."),
        Room("north_clinic", (5, 0), name="North Clinic",
             desc="A rural clinic low on supplies."),
    ), edges=(
        ("repair_camp", "crossroads"),
        ("shelter", "crossroads"),
        ("crossroads", "south_bank"),
        ("south_bank", "bridge_deck"),
        ("bridge_deck", "north_bank"),
        ("north_bank", "north_clinic"),
    )))

    s.agent("engineer-1", template="engineer", name="Sam the engineer",
            skills=["repair.mechanical"], at="repair_camp", holds=["radio-eng"])
    s.agent("medic-1", template="medic", name="Val the medic",
            skills=["medical.basic"], at="shelter", holds=["radio-med"])
    s.agent("coord-1", template="coordinator", name="Rae the coordinator",
            at="crossroads", holds=["radio-coord"])

    for radio_id in ("radio-eng", "radio-med", "radio-coord"):
        s.item(radio_id, template="handheld_radio", name="handheld radio",
               components=[Carryable(), Radio("rescue-net")])

    s.item("toolbox-1", template="toolbox", name="heavy toolbox", at="repair_camp",
           components=[Carryable(weight=2),
                       RepairTool(power=1, skill="repair.mechanical")])
    s.fixture("medkit-cache", template="cache", name="medkit cache", at="shelter",
              components=[Stockpile(("medkit",))], state={"medkit": 2})
    s.fixture("clinic-ward", template="ward", name="clinic ward", at="north_clinic",
              components=[Stockpile(("medkit",))], state={"medkit": 0})
    s.fixture("bridge-1", template="bridge", name="the river bridge", at="bridge_deck",
              desc="Its deck plates buckled in the storm.",
              components=[Damageable(),
                          Blocks(routes=(("bridge_deck", "north_bank"),), min=2)],
              state={"integrity": 0, "max_integrity": 2})

    s.use(inventory_pack(take_ms=Duration(450, 650)),
          resources_pack(["medkit"], transfer_ms=Duration(500, 750)),
          comms_pack(say=True, radio=True),
          damage_pack(repair_ms=Duration(2_800, 3_500)))
    s.action(move_to_action(hop_ms=Duration(1_700, 2_400)))

    s.goal("repair_bridge", state_at_least("bridge-1", "integrity", 2),
           "Restore the bridge's structural integrity.", deadline_ms=120_000, public=False)
    s.goal("open_passage", route_open_between("bridge_deck", "north_bank"),
           "Reopen the bridge crossing.", deadline_ms=140_000, public=False)
    s.goal("deliver_medkits", state_at_least("clinic-ward", "medkit", 2),
           "Deliver two medkits to the north clinic.", deadline_ms=240_000)

    s.perception(PerceptionSpec(sight=0, minimap=False))
    s.theme({
        "template:engineer": Glyph("🧑‍🔧", "E", "#f0c46c"),
        "template:medic": Glyph("🧑‍⚕️", "M", "#5fd68a"),
        "template:coordinator": Glyph("🧭", "C", "#53d0f0"),
        "template:toolbox": Glyph("🧰", "t"),
        "template:handheld_radio": Glyph("📻", "r"),
        "template:cache": Glyph("🎒", "c"),
        "template:ward": Glyph("🏥", "w"),
        "template:bridge": Glyph("🌉", "B", "#a99cf0"),
    })
    s.policy(EventDriven(heartbeat_ms=8_000, batch_window_ms=250))
    s.config(RuntimeConfig(latencies={"local": Duration(300, 700),
                                      "radio": Duration(1_200, 3_000)}))
    return s.build()


def solution_runners() -> dict:
    """A known-good crew: scripted engineer, reactive medic. Used by tests
    and the demo trace."""

    def engineer(obs, mem):
        if obs.busy:
            return None  # mid-action (e.g. walking); decide again when free
        place = obs.place.get("id")
        carrying = {v["id"] for v in obs.inventory}
        if "toolbox-1" not in carrying and place == "repair_camp":
            return Act("take", {"item": "toolbox-1"})
        if "toolbox-1" in carrying and place != "bridge_deck":
            return Act("move_to", {"dest": "bridge_deck"})
        if place == "bridge_deck":
            bridge = next((v for v in obs.sight if v["id"] == "bridge-1"), None)
            if bridge and bridge["state"]["integrity"] < bridge["state"]["max_integrity"]:
                if not mem.get("repairing"):
                    mem["repairing"] = True
                    return Act("repair", {"item": "toolbox-1", "target": "bridge-1"})
                mem["repairing"] = False
                return Act("repair", {"item": "toolbox-1", "target": "bridge-1"})
            if bridge and not mem.get("announced"):
                mem["announced"] = True
                return Act("radio", {"body": "bridge repaired — road to the clinic is open"})
        return None

    def medic(obs, mem):
        place = obs.place.get("id")
        if any("open" in str(m.get("body", "")) for m in obs.messages):
            mem["bridge_open"] = True
        if obs.busy:
            return None  # note the message above, but finish the current walk first
        if place == "shelter" and not mem.get("collected"):
            mem["collected"] = True
            return Act("collect", {"source": "medkit-cache", "resource": "medkit"})
        if place == "shelter" and mem.get("collected"):
            return Act("move_to", {"dest": "south_bank"})
        if place == "south_bank" and mem.get("bridge_open"):
            return Act("move_to", {"dest": "north_clinic"})
        if place == "north_clinic":
            return Act("deposit", {"target": "clinic-ward", "resource": "medkit"})
        return None

    return {
        "engineer-1": PolicyRunner(engineer),
        "medic-1": PolicyRunner(medic),
        "coord-1": ScriptedRunner([Act("radio", {"body": "teams check in, storm has passed"})]),
    }
