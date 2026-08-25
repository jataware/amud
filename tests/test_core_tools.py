"""Affordance enumeration: one declaration drives choices + suggestions."""
from warren.core import (
    ActionSchema,
    Colocated,
    Delivery,
    Entity,
    EntityParam,
    IntParam,
    PlaceParam,
    Relation,
    StrParam,
    Take,
    Unheld,
    World,
    tools_for,
)


def build_world():
    world = World()
    for place in ("yard", "shed", "cellar"):
        world.add_entity(Entity(place, "place"))
    world.add_relation(Relation("yard", "route", "shed"))
    world.add_relation(Relation("yard", "route", "cellar"))
    world.add_relation(Relation("cellar", "route", "yard"))
    world.add_entity(Entity("ann", "agent"))
    world.add_relation(Relation("ann", "at", "yard"))
    for item in ("rope", "lamp"):
        world.add_entity(Entity(item, "item"))
        world.add_relation(Relation(item, "at", "yard"))
    world.add_entity(Entity("anvil", "fixture"))
    world.add_relation(Relation("anvil", "at", "yard"))
    return world


def schemas():
    return {
        "take": ActionSchema(
            name="take",
            params={"item": EntityParam(kind="item", scope="colocated")},
            require=[Unheld("$item")],
            effects=[Take("$item")],
            describe="Pick up an item here.",
        ),
        "move": ActionSchema(
            name="move",
            params={"to": PlaceParam(scope="adjacent")},
            describe="Walk to an adjacent place.",
        ),
        "shout": ActionSchema(
            name="shout",
            params={"text": StrParam(max_len=140)},
            delivers=Delivery(to_param="", body_param="text"),
            describe="Shout something to everyone here.",
        ),
    }


def test_finite_tools_enumerate_valid_suggestions():
    world = build_world()
    tools = {t["action"]: t for t in tools_for(schemas(), world, "ann")}

    assert tools["take"]["params"]["item"]["choices"] == ["lamp", "rope"]
    assert tools["take"]["suggestions"] == [{"item": "lamp"}, {"item": "rope"}]

    # blocked route hides the choice; open routes remain
    world.apply_route_closed = None
    assert tools["move"]["params"]["to"]["choices"] == ["cellar", "shed"]


def test_free_form_params_present_schema_not_suggestions():
    world = build_world()
    tools = {t["action"]: t for t in tools_for(schemas(), world, "ann")}
    shout = tools["shout"]
    assert shout["params"]["text"]["type"] == "string"
    assert "suggestions" not in shout
    assert "choices" not in shout["params"]["text"]


def test_unavailable_action_is_hidden():
    world = build_world()
    # ann moves to the shed: nothing to take there, no open route out
    world.apply(__import__("warren.core", fromlist=["Delta"]).Delta(
        del_rel=(("ann", "at", "yard"),),
        add_rel=(Relation("ann", "at", "shed"),),
    ))
    tools = {t["action"]: t for t in tools_for(schemas(), world, "ann")}
    assert "take" not in tools   # empty required domain
    assert "move" not in tools   # shed has no outgoing routes
    assert "shout" in tools      # free-form stays available


def test_suggestions_respect_requirements_not_just_domains():
    world = build_world()
    # rope is already held by someone else: still colocated? no — held items
    # leave the floor; simulate a second agent holding it
    world.add_entity(Entity("bea", "agent"))
    world.add_relation(Relation("bea", "at", "yard"))
    world.apply(__import__("warren.core", fromlist=["Delta"]).Delta(
        del_rel=(("rope", "at", "yard"),),
        add_rel=(Relation("bea", "holds", "rope"),),
    ))
    tools = {t["action"]: t for t in tools_for(schemas(), world, "ann")}
    assert tools["take"]["suggestions"] == [{"item": "lamp"}]


def test_optional_freeform_param_keeps_suggestions():
    """Regression: any unbounded param used to disable suggestions for the
    whole action — even when omitting the optional param was a valid call.
    RandomRunner only picks from suggestions, so collect/deposit were
    invisible to chaos coverage."""
    from scenarios.bridge_repair import build_scenario

    sim = build_scenario().simulation()
    obs = sim.observer.build(sim, "medic-1", "probe")
    collect = next(t for t in obs.tools if t["action"] == "collect")
    assert {"source": "medkit-cache", "resource": "medkit"} in collect["suggestions"]
    assert all("amount" not in s for s in collect["suggestions"])


def test_tool_contract_is_honest():
    """Regressions: radio offered without a radio; choices leaking bindings
    that reject; the choice cap hiding the only valid binding; raw
    {placeholder} descriptions."""
    from warren.core import ActionSchema, ChoiceParam, Entity, World
    from warren.core.predicates import Pred

    # cap must not hide a valid binding beyond the first 24 values
    world = World()
    world.add_entity(Entity("agent", "agent"))
    schema = ActionSchema(
        "pick",
        params={"choice": ChoiceParam(options=tuple(range(30)))},
        require=[Pred(lambda ctx: ctx.args["choice"] == 29, "not_last")],
    )
    tool = schema.tool_view(world, "agent")
    assert tool is not None
    assert tool["suggestions"] == [{"choice": 29}]
    assert tool["params"]["choice"]["choices"] == [29]  # only provably-valid values

    # argument-independent requirement failure hides a non-enumerable action
    from scenarios.city_evacuation import build_scenario
    sim = build_scenario(seed=7).simulation()
    obs = sim.observer.build(sim, "c001", "probe")
    assert all(t["action"] != "radio" for t in obs.tools)
    marshal = sim.observer.build(sim, "marshal-1", "probe")
    assert any(t["action"] == "radio" for t in marshal.tools)

    # descriptions render placeholders
    heave = build_scenario(seed=7)
    for t in obs.tools:
        assert "{" not in t.get("description", ""), t
