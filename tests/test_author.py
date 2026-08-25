"""Authoring DSL: fluent building, validation errors that teach."""
import pytest

from warren.author import ScenarioDef, ScenarioError
from warren.mechanics import Blocks, Carryable, Damageable, inventory_pack, damage_pack
from warren.perception import Glyph, PerceptionSpec
from warren.runtime import Act
from warren.agents import ScriptedRunner
from warren.runtime.goals import state_at_least
from warren.space import GridSpace, Room, RoomSpace, Terrain, move_to_action


def small_scenario() -> ScenarioDef:
    s = ScenarioDef("test_town", desc="A tiny test town.")
    s.space(RoomSpace("town", rooms=(
        Room("inn", (0, 0), name="The Inn"),
        Room("yard", (1, 0)),
    ), edges=(("inn", "yard"),)))
    s.agent("ann", at="inn")
    s.item("mug", at="yard", components=[Carryable()])
    s.use(inventory_pack())
    s.action(move_to_action(hop_ms=100))
    s.goal("fetch", state_at_least("ann", "done", 1), "Fetch the mug.")
    return s


def test_build_and_run_end_to_end():
    scenario = small_scenario().build()
    sim = scenario.simulation(seed=1, runners={
        "ann": ScriptedRunner([
            Act("move_to", {"dest": "yard"}),
            Act("take", {"item": "mug"}),
        ]),
    })
    sim.run(until_ms=30_000)
    assert sim.world.holder_of("mug") == "ann"
    # the scenario itself is a run factory: genesis stays pristine
    assert scenario.world.holder_of("mug") is None


def test_duplicate_entity_error_teaches():
    s = small_scenario()
    with pytest.raises(ScenarioError, match="unique id"):
        s.agent("ann", at="inn")


def test_placement_at_unknown_place_mentions_grid_naming():
    s = small_scenario()
    s.agent("bob", at="atlantis")
    with pytest.raises(ScenarioError, match="space:x,y"):
        s.build()


def test_agent_without_place_rejected():
    s = ScenarioDef("floaty")
    s.agent("ghost")
    with pytest.raises(ScenarioError, match="has no place"):
        s.build()


def test_action_collision_requires_replace():
    s = small_scenario()
    with pytest.raises(ScenarioError, match="replace=True"):
        s.use(inventory_pack())


def test_blocks_referencing_missing_route_rejected():
    s = ScenarioDef("broken_bridge")
    s.space(RoomSpace("t", rooms=(Room("a", (0, 0)), Room("b", (1, 0))), edges=()))
    s.agent("ann", at="a")
    s.fixture("dam", at="a", components=[Damageable(), Blocks(routes=(("a", "b"),))],
              state={"integrity": 0, "max_integrity": 1})
    s.use(damage_pack())
    with pytest.raises(ScenarioError, match="no such route"):
        s.build()


def test_multichar_glyph_rejected():
    s = small_scenario()
    s.theme({"kind:agent": Glyph("🙂", "ab")})
    with pytest.raises(ScenarioError, match="one character"):
        s.build()


def test_grid_and_room_spaces_compose():
    s = ScenarioDef("mixed")
    s.space(
        RoomSpace("village", rooms=(Room("gate", (0, 0)),)),
        GridSpace("wild", rows=["..."], legend={".": Terrain("grass")}),
    )
    from warren.space import link
    link(s.world, "gate", "wild:0,0")
    s.agent("ann", at="gate")
    s.action(move_to_action())
    scenario = s.build()
    assert scenario.world.maybe("wild:2,0") is not None


def test_simulations_are_independent_runs():
    """Regression: Scenario.simulation() used to hand every run the same
    mutable world, so run 1's end state became run 2's genesis."""
    from warren.core.world import serialize_world

    scenario = small_scenario().build()
    genesis = serialize_world(scenario.world)
    first = scenario.simulation(seed=1, runners={
        "ann": ScriptedRunner([
            Act("move_to", {"dest": "yard"}),
            Act("take", {"item": "mug"}),
        ]),
    })
    first.run(until_ms=30_000)
    assert first.world.holder_of("mug") == "ann"

    second = scenario.simulation(seed=2)
    assert second.world is not first.world
    assert second.world.holder_of("mug") is None
    assert serialize_world(second.world) == genesis


def test_simulations_share_no_mutable_configuration():
    """Regression: runs shared RuntimeConfig dicts, ActionSchema objects, and
    the Theme — mutating one run silently changed the next."""
    scenario = small_scenario().build()
    a = scenario.simulation()
    b = scenario.simulation()
    assert a.config is not b.config
    assert a.engine.schemas["move_to"] is not b.engine.schemas["move_to"]
    assert a.observer.theme is not b.observer.theme
    a.config.durations["sentinel"] = 123
    a.engine.schemas["move_to"].describe = "mutated"
    assert "sentinel" not in b.config.durations
    assert b.engine.schemas["move_to"].describe != "mutated"
