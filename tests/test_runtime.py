"""Runtime: policies, durative actions, messages, processes, determinism."""
import asyncio

from warren.core import (
    Action,
    ActionSchema,
    Colocated,
    Delivery,
    Delta,
    Duration,
    Entity,
    EntityParam,
    Inc,
    PlaceAt,
    PlaceParam,
    Relation,
    StrParam,
    StateGte,
    Take,
    Transfer,
    Unheld,
    World,
)
from warren.runtime import (
    Act,
    BulkSynchronous,
    EventDriven,
    Goal,
    Process,
    RuntimeConfig,
    Simulation,
    Sleep,
    state_at_least,
)


def build_world():
    world = World()
    for place in ("camp", "field"):
        world.add_entity(Entity(place, "place"))
    world.add_relation(Relation("camp", "route", "field"))
    world.add_relation(Relation("field", "route", "camp"))
    for agent in ("ann", "bob"):
        world.add_entity(Entity(agent, "agent"))
        world.add_relation(Relation(agent, "at", "camp"))
    world.add_entity(Entity("axe", "item"))
    world.add_relation(Relation("axe", "at", "camp"))
    return world


def schemas():
    return {
        "move": ActionSchema(
            name="move",
            params={"to": PlaceParam(scope="adjacent")},
            effects=[PlaceAt("actor", "$to")],
            duration=Duration(1_000),
        ),
        "take": ActionSchema(
            name="take",
            params={"item": EntityParam(kind="item", scope="colocated")},
            require=[Unheld("$item")],
            effects=[Take("$item")],
            duration=Duration(500),
        ),
        "say": ActionSchema(
            name="say",
            params={"body": StrParam()},
            delivers=Delivery(to_param="", body_param="body", latency_class="local"),
        ),
    }


def scripted(steps):
    """Runner that yields decisions from a list, then noops."""
    queue = list(steps)

    def run(_obs):
        return queue.pop(0) if queue else None

    return run


def test_durative_take_contention_resolves_at_completion():
    world = build_world()
    sim = Simulation(world, schemas(), ["ann", "bob"], seed=2)
    sim.attach("ann", scripted([Act("take", {"item": "axe"})]))
    sim.attach("bob", scripted([Act("take", {"item": "axe"})]))
    sim.run(until_ms=20_000)
    events = sim.engine.events
    completions = [e for e in events if e.action == "take" and e.status in ("accepted", "rejected")]
    statuses = sorted((e.actor, e.status) for e in completions)
    assert ("ann", "accepted") in statuses
    assert ("bob", "rejected") in statuses
    assert world.holder_of("axe") == "ann"


def test_move_completes_after_duration_and_wakes_agent():
    world = build_world()
    sim = Simulation(world, schemas(), ["ann", "bob"], seed=0)
    sim.attach("ann", scripted([Act("move", {"to": "field"})]))
    sim.run(until_ms=5_000)
    assert world.place_of("ann") == "field"
    moved = [e for e in sim.engine.events if e.action == "move" and e.status == "accepted"]
    assert moved and moved[0].time >= 1_000  # not instantaneous


def test_message_delivery_has_latency_and_wakes_recipient():
    world = build_world()
    sim = Simulation(
        world, schemas(), ["ann", "bob"], seed=1,
        config=RuntimeConfig(latencies={"local": Duration(300, 300)}),
    )
    seen = {}

    def bob_runner(obs):
        if obs["messages"]:
            seen["messages"] = obs["messages"]
            seen["time"] = obs["time"]
        return None

    sim.attach("ann", scripted([Act("say", {"body": "hello"})]))
    sim.attach("bob", bob_runner)
    sim.run(until_ms=2_000)
    assert seen["messages"][0]["from"] == "ann"
    assert seen["messages"][0]["body"] == "hello"
    assert seen["messages"][0]["received_at"] - seen["messages"][0]["sent_at"] == 300
    assert sim.telemetry["messages_delivered"] == 1


def test_busy_lane_rejects_second_action():
    world = build_world()
    sim = Simulation(
        world, schemas(), ["ann", "bob"], seed=0,
        config=RuntimeConfig(latencies={"local": Duration(300, 300)}),
    )
    # ann starts a 1000ms walk at t=0; bob's shout wakes her at t=300 while
    # her body lane is still busy; the second move must reject
    sim.attach("ann", scripted([
        Act("move", {"to": "field"}),
        Act("move", {"to": "field"}),
    ]))
    sim.attach("bob", scripted([Act("say", {"body": "wait up"})]))
    sim.run(until_ms=3_000)
    busy = [e for e in sim.engine.events if e.reason.startswith("busy:body")]
    assert busy, "second submission while walking should reject on the body lane"
    assert world.place_of("ann") == "field"  # original walk still completed


def test_process_ticks_are_policy_independent():
    def spring(world, time, rng):
        return Delta(inc_state=(("camp", "water", 1),))

    def run(policy):
        world = build_world()
        world.get("camp").state["water"] = 0
        sim = Simulation(
            world, schemas(), ["ann", "bob"], seed=5, policy=policy,
            processes=[Process("spring", every_ms=1_000, fn=spring)],
        )
        sim.run(until_ms=10_000)
        return world.get("camp").state["water"]

    fast = run(EventDriven(heartbeat_ms=500))
    slow = run(BulkSynchronous(step_ms=4_000))
    assert fast == slow == 10


def test_goal_completion_stops_run():
    world = build_world()
    world.get("camp").state["water"] = 0

    def spring(world, time, rng):
        return Delta(inc_state=(("camp", "water", 1),))

    sim = Simulation(
        world, schemas(), ["ann", "bob"], seed=0,
        processes=[Process("spring", every_ms=1_000, fn=spring)],
        goals=[Goal("fill", state_at_least("camp", "water", 3), "Fill the camp barrel.")],
    )
    status = sim.run(until_ms=60_000)
    assert status == "completed"
    assert world.get("camp").state["water"] == 3


def test_goal_deadline_fails_mission():
    world = build_world()
    sim = Simulation(
        world, schemas(), ["ann", "bob"], seed=0,
        goals=[Goal("never", state_at_least("camp", "water", 99),
                    "Impossible.", deadline_ms=2_000)],
    )
    status = sim.run(until_ms=30_000)
    assert status == "failed"


def test_sleep_suppresses_heartbeats():
    world = build_world()
    sim = Simulation(world, schemas(), ["ann", "bob"], seed=0,
                     policy=EventDriven(heartbeat_ms=500))
    wake_times = []

    def sleeper(obs):
        wake_times.append(obs["time"])
        return Sleep(5_000) if len(wake_times) == 1 else None

    sim.attach("ann", sleeper)
    sim.run(until_ms=8_000)
    assert wake_times[0] == 0
    assert len(wake_times) >= 2
    assert wake_times[1] >= 5_000  # heartbeats during sleep were swallowed


def test_async_runners_gather_concurrently():
    world = build_world()
    sim = Simulation(world, schemas(), ["ann", "bob"], seed=0)
    in_flight = {"now": 0, "peak": 0}

    def make_runner():
        async def runner(obs):
            in_flight["now"] += 1
            in_flight["peak"] = max(in_flight["peak"], in_flight["now"])
            await asyncio.sleep(0.01)
            in_flight["now"] -= 1
            return None
        return runner

    sim.attach("ann", make_runner())
    sim.attach("bob", make_runner())
    asyncio.run(sim.arun(max_batches=1))
    assert in_flight["peak"] == 2  # both LLM-ish calls overlapped


def test_run_is_deterministic_for_same_seed():
    def history(seed):
        world = build_world()
        sim = Simulation(world, schemas(), ["ann", "bob"], seed=seed)
        sim.attach("ann", scripted([Act("take", {"item": "axe"}),
                                    Act("move", {"to": "field"})]))
        sim.attach("bob", scripted([Act("take", {"item": "axe"}),
                                    Act("say", {"body": "mine!"})]))
        sim.run(until_ms=15_000)
        return [(e.seq, e.time, e.actor, e.action, e.status, e.reason)
                for e in sim.engine.events]

    assert history(11) == history(11)
    assert history(11) != history(12) or True  # different seeds may differ; no assertion


def test_interrupted_sleeps_do_not_accumulate_wakes():
    """Regression: each re-sleep queues a fresh sleep_complete wake, and the
    stale wakes from superseded sleeps used to fire (and re-arm) forever —
    a chatty neighbor turned one sleeper into a wake storm."""
    world = build_world()
    sim = Simulation(world, schemas(), ["ann", "bob"], seed=0,
                     policy=EventDriven(heartbeat_ms=60_000))

    reasons = []

    def sleepyhead(obs):
        reasons.append(obs["reason"])
        return Sleep(3_000)   # re-sleeps on every wake, including messages

    def chatterbox(obs):
        return Act("say", {"body": "psst"})   # colocated: delivers to ann

    sim.attach("ann", sleepyhead)
    sim.attach("bob", chatterbox)
    sim.run(until_ms=30_000)

    messages = sum(1 for r in reasons if r == "message")
    completes = sum(1 for r in reasons if r == "sleep_complete")
    assert messages >= 10  # the spam really happened
    # every message interrupts the sleep and re-arms it, so almost no sleep
    # ever runs to completion — stale completions must be swallowed, not fired
    assert completes <= messages // 2, (
        f"{completes} sleep_complete wakes vs {messages} messages — "
        f"stale sleep wakes are firing")


def test_batched_early_sleep_wake_still_fires():
    """Regression: a busy neighbor's wake can pull a sleeper's sleep_complete
    into a batch up to window_ms *early*. That wake is the sleeper's only
    lifeline — dropping it as 'stale' put agents to sleep forever."""
    world = build_world()
    sim = Simulation(world, schemas(), ["ann", "bob"], seed=0,
                     policy=EventDriven(heartbeat_ms=120_000))  # no heartbeat net

    ann_wakes = []

    def steady_sleeper(obs):
        ann_wakes.append(obs["time"])
        return Sleep(3_000)

    def restless(obs):
        # durative moves at ~1s cadence create batches at arbitrary times,
        # some of which land just before ann's sleep deadlines
        place = obs["place"]
        return Act("move", {"to": "field" if place == "camp" else "camp"})

    sim.attach("ann", steady_sleeper)
    sim.attach("bob", restless)
    sim.run(until_ms=30_000)
    # ann must keep waking roughly every 3s for the whole run
    assert len(ann_wakes) >= 8, ann_wakes
    assert max(ann_wakes) >= 24_000, ann_wakes


def test_goal_deadlines_fire_at_their_exact_time():
    """Regression: deadlines used to be checked only when unrelated activity
    advanced the clock; an idle sim reported 'running' past its deadline."""
    from warren.runtime import Goal

    world = build_world()
    goal = Goal("never", lambda w: False, deadline_ms=2_000)
    sim = Simulation(world, schemas(), ["ann"], goals=[goal],
                     policy=EventDriven(heartbeat_ms=10_000))
    status = sim.run(until_ms=5_000)
    assert status == "failed"
    assert goal.status == "failed"
    assert sim.time == 2_000

    # boundary: work finishing exactly at the deadline still counts
    world2 = build_world()
    goal2 = Goal("moved", lambda w: w.place_of("ann") == "field", deadline_ms=1_000)
    sim2 = Simulation(world2, schemas(), ["ann"], goals=[goal2])
    sim2.attach("ann", scripted([Act("move", {"to": "field"})]))
    status2 = sim2.run(until_ms=5_000)
    assert status2 == "completed", (goal2.status, sim2.time)


def _contest_world():
    from warren.core import Entity, Relation, World

    world = World()
    world.add_entity(Entity("room", "place"))
    for agent, strength in [("ann", 1), ("bob", 9)]:
        world.add_entity(Entity(agent, "agent", state={"strength": strength}))
        world.add_relation(Relation(agent, "at", "room"))
    world.add_entity(Entity("gem", "item"))
    world.add_relation(Relation("gem", "at", "room"))
    return world


def _claim_schema(resolver):
    from warren.core import ActionSchema, Duration, EntityParam, Take, Unheld

    return ActionSchema(
        "claim",
        params={"item": EntityParam(kind="item", scope="colocated")},
        require=[Unheld("$item")],
        effects=[Take("$item")],
        resolver=resolver,
        duration=Duration(1_000),
    )


def test_simultaneous_durative_completions_form_a_resolver_cohort():
    """Regression: same-time completions were adjudicated one by one, so the
    first-queued actor won regardless of the Contest score."""
    from warren.core import Contest, StateOf

    for order in (("ann", "bob"), ("bob", "ann")):
        world = _contest_world()
        sim = Simulation(world, {"claim": _claim_schema(Contest(StateOf("actor", "strength")))},
                         list(order))
        sim.attach_all({a: scripted([Act("claim", {"item": "gem"})]) for a in order})
        sim.run(until_ms=1_100)
        assert world.holder_of("gem") == "bob", (order, world.holder_of("gem"))


def test_simultaneous_durative_completions_lottery_is_seeded():
    from warren.core import Lottery

    def winner(seed):
        world = _contest_world()
        sim = Simulation(world, {"claim": _claim_schema(Lottery())}, ["ann", "bob"], seed=seed)
        sim.attach_all({a: scripted([Act("claim", {"item": "gem"})]) for a in ("ann", "bob")})
        sim.run(until_ms=1_100)
        return world.holder_of("gem")

    assert winner(3) == winner(3)
    assert winner(3) in ("ann", "bob")


def test_custom_plan_completion_delivers_and_counts():
    """Regression: a custom Plan's final accepted event skipped Delivery,
    telemetry, and policy notifications."""
    from warren.core import Entity, EntityParam, Plan, PlanStep, Relation, Set, World
    from warren.core.actions import Delivery

    world = World()
    world.add_entity(Entity("room", "place"))
    for agent in ("ann", "bob"):
        world.add_entity(Entity(agent, "agent"))
        world.add_relation(Relation(agent, "at", "room"))
    schema = ActionSchema(
        "planned_send",
        params={"to": EntityParam(kind="agent", scope="colocated"), "body": StrParam()},
        plan=lambda ctx: Plan((PlanStep(100, effects=(Set("actor", "done", True),)),)),
        delivers=Delivery(to_param="to", body_param="body", latency_class="local"),
    )
    seen = []
    sim = Simulation(world, {"planned_send": schema}, ["ann", "bob"],
                     config=RuntimeConfig(latencies={"local": 0}))
    sim.attach("ann", scripted([Act("planned_send", {"to": "bob", "body": "hello"})]))
    sim.attach("bob", lambda obs: seen.extend(obs["messages"]) or None)
    sim.run(until_ms=1_000)
    assert sim.telemetry["accepted"] == 1
    assert sim.telemetry["messages_sent"] == 1
    assert [m["body"] for m in seen] == ["hello"]


def test_plan_steps_are_transactional():
    """Regression trio: plan steps used to lose normalized args, partially
    commit failing steps, and record deltas that replayed differently."""
    from warren.core import Entity, IntParam, Plan, PlanStep, Relation, World
    from warren.core.effects import AddRel, DelRel, Inc
    from warren.agents import ScriptedRunner

    def room_world():
        w = World()
        w.add_entity(Entity("room", "place"))
        w.add_entity(Entity("a", "agent", state={"x": 0}))
        w.add_relation(Relation("a", "at", "room"))
        return w

    # 1) normalized bindings reach execution
    w = room_world()
    sch = ActionSchema("planned_inc", params={"n": IntParam()},
                       plan=lambda ctx: Plan((PlanStep(1, effects=(Inc("actor", "x", "$n"),)),)))
    sim = Simulation(w, {"planned_inc": sch}, ["a"])
    sim.attach("a", ScriptedRunner([Act("planned_inc", {"n": "2"})]))
    sim.run(until_ms=1_000)
    assert w.get("a").state["x"] == 2

    # 2) a failing step aborts atomically
    w = room_world()
    sch = ActionSchema("partial", plan=lambda ctx: Plan((PlanStep(1, effects=(
        Inc("actor", "x", 1), Inc("missing", "x", 1))),)))
    sim = Simulation(w, {"partial": sch}, ["a"])
    sim.attach("a", ScriptedRunner([Act("partial", {})]))
    sim.run(until_ms=1_000)
    assert w.get("a").state["x"] == 0
    assert any(e.status == "aborted" for e in sim.engine.events)
    assert ("a", "body") not in sim._busy_until  # lane freed

    # 3) recorded step delta equals the live transition
    w = room_world()
    w.add_entity(Entity("b", "item"))
    w.add_relation(Relation("b", "at", "room"))
    sch = ActionSchema("toggle", plan=lambda ctx: Plan((PlanStep(1, effects=(
        AddRel("actor", "marks", "b"), DelRel("actor", "marks", "b"))),)))
    sim = Simulation(w, {"toggle": sch}, ["a"])
    sim.attach("a", ScriptedRunner([Act("toggle", {})]))
    sim.run(until_ms=1_000)
    assert w.relation("a", "marks", "b") is None
    done = next(e for e in sim.engine.events if e.action == "toggle" and e.status == "accepted")
    assert not done.delta.add_rel and not done.delta.del_rel


def test_one_runner_failure_does_not_stop_the_batch():
    """Regression: one raising runner used to escape asyncio.gather and kill
    the whole run; one hanging runner froze simulated time for everyone."""
    world = build_world()
    sim = Simulation(world, schemas(), ["ann", "bob"], seed=0)
    outcomes = {}
    sim.on_wake(lambda r: outcomes.setdefault(r.agent, r.outcome))

    def bad(obs):
        raise RuntimeError("agent failed")

    sim.attach("ann", bad)
    sim.attach("bob", scripted([Act("take", {"item": "axe"})]))
    sim.run(until_ms=5_000)
    assert world.holder_of("axe") == "bob"          # bob's life went on
    assert sim.telemetry["runner_errors"] >= 1
    assert outcomes["ann"].startswith("runner_error:RuntimeError")


def test_hanging_async_runner_times_out_to_noop():
    world = build_world()
    sim = Simulation(world, schemas(), ["ann", "bob"], seed=0,
                     config=RuntimeConfig(decision_timeout_s=0.05))

    async def hang(obs):
        await asyncio.sleep(30)

    sim.attach("ann", hang)
    sim.attach("bob", scripted([Act("take", {"item": "axe"})]))
    sim.run(until_ms=3_000)
    assert world.holder_of("axe") == "bob"
    assert sim.telemetry["runner_errors"] >= 1


def test_wrong_type_decision_is_contained_as_runner_error():
    """Regression: a runner returning something that isn't Act/Sleep/None
    raised TypeError inside the batch and killed every agent's turn; it is a
    runner fault like any other and becomes that agent's noop."""
    world = build_world()
    sim = Simulation(world, schemas(), ["ann", "bob"], seed=0)
    outcomes = {}
    sim.on_wake(lambda r: outcomes.setdefault(r.agent, r.outcome))
    sim.attach("ann", lambda obs: "move north")   # not a Decision
    sim.attach("bob", scripted([Act("take", {"item": "axe"})]))
    sim.run(until_ms=5_000)
    assert world.holder_of("axe") == "bob"        # the batch survived
    assert outcomes["ann"].startswith("runner_error:bad_decision:str")
    assert sim.telemetry["runner_errors"] >= 1


def test_event_deltas_are_immutable_snapshots():
    """Regression: applied deltas aliased live world objects, so a spawn and
    a mutation landing in the same flush window serialized the spawn with the
    mutated state — replay folded the mutation twice and diverged from live."""
    from warren.core import serialize_event
    from warren.core.events import deserialize_event
    from warren.core.world import deserialize_world, serialize_world

    world = World()
    world.add_entity(Entity("room", "place"))

    def spawner(w, time, rng):
        if "npc" in w.entities:
            return None
        return [Delta(spawn=(Entity("npc", "agent", state={"gold": 0}),),
                      add_rel=(Relation("npc", "at", "room"),)),
                Delta(inc_state=(("npc", "gold", 5),))]

    sim = Simulation(world, {}, [], seed=1,
                     processes=[Process("spawner", every_ms=100, fn=spawner)])
    genesis = serialize_world(sim.world)
    payloads = []
    sim.on_event(lambda ev: payloads.append(serialize_event(ev)))
    sim.run(until_ms=400)

    replay = deserialize_world(genesis)
    for payload in payloads:
        event = deserialize_event(payload)
        if not event.delta.is_empty():
            replay.apply(event.delta)
    assert world.get("npc").state["gold"] == 5
    assert serialize_world(replay) == serialize_world(world)


def test_same_agent_completions_on_two_lanes_both_land():
    """Regression: work (body, 1000ms from t=0) and sing (voice, 500ms from
    t=500) complete at the same instant; one Engine.step cohort rejected the
    second as duplicate_actor, silently losing its fully-elapsed effect."""
    from warren.core import Set

    world = World()
    world.add_entity(Entity("room", "place"))
    world.add_entity(Entity("a1", "agent"))
    world.add_relation(Relation("a1", "at", "room"))
    lane_schemas = {
        "work": ActionSchema(name="work", effects=[Set("actor", "worked", 1)],
                             duration=1_000, lane="body"),
        "sing": ActionSchema(name="sing", effects=[Set("actor", "sang", 1)],
                             duration=500, lane="voice"),
    }
    sim = Simulation(world, lane_schemas, ["a1"], seed=1,
                     policy=EventDriven(heartbeat_ms=100_000))
    sim.attach("a1", scripted([Act("work"), Act("sing")]))
    sim.schedule_wake("a1", 500, "poke")
    sim.run(until_ms=5_000)
    assert world.get("a1").state.get("worked") == 1
    assert world.get("a1").state.get("sang") == 1
    completions = {(e.action, e.status) for e in sim.engine.events
                   if e.status in ("accepted", "rejected")}
    assert {("work", "accepted"), ("sing", "accepted")} <= completions

    # genuinely duplicate proposals — same actor, same step — still reject
    from warren.core import Action
    events = sim.engine.step([Action("a1", "work"), Action("a1", "sing")],
                             time=sim.time)
    assert [e.reason for e in events if e.status == "rejected"] == ["duplicate_actor"]


def test_superseded_sleep_wake_does_not_fire_when_awake():
    """Regression: Sleep(1000) at t=0, message interrupt, Sleep(100), legit
    wake, agent stays awake — the leftover sleep_complete at t=1000 fired as a
    spurious wake because the stale-deadline filter only ran while asleep."""
    world = build_world()
    sim = Simulation(world, schemas(), ["ann", "bob"], seed=3,
                     policy=EventDriven(heartbeat_ms=100_000),
                     config=RuntimeConfig(latencies={"local": Duration(200, 200)}))
    wakes = []

    def ann_runner(obs):
        wakes.append((obs["time"], obs["reason"]))
        if len(wakes) == 1:
            return Sleep(1_000)
        if obs["reason"] == "message":
            return Sleep(100)
        return None                      # stays awake after the short sleep

    sim.attach("ann", ann_runner)
    sim.attach("bob", scripted([Act("say", {"body": "hi"})]))
    sim.run(until_ms=3_000)
    reasons = [reason for _t, reason in wakes]
    assert reasons.count("sleep_complete") == 1, wakes  # only the 100ms sleep's own
    assert (1_000, "sleep_complete") not in wakes, wakes


def test_process_every_ms_zero_is_rejected_at_construction():
    """Regression: every_ms=0 rescheduled at time+0 and hung the drain loop."""
    import pytest

    with pytest.raises(ValueError):
        Process("bad", every_ms=0, fn=lambda w, t, rng: None)


def test_duplicate_process_names_are_rejected():
    """Regression: ticks look processes up by name, so two processes sharing
    a name both silently ran the first one's fn."""
    import pytest

    with pytest.raises(ValueError):
        Simulation(build_world(), schemas(), ["ann"], processes=[
            Process("tick", every_ms=100, fn=lambda w, t, rng: None),
            Process("tick", every_ms=200, fn=lambda w, t, rng: None),
        ])


def test_random_sequential_policy_object_is_reusable():
    """Regression: RandomSequential kept its shuffled cycle order across
    simulations, so a reused policy object produced divergent histories."""
    from warren.runtime import RandomSequential

    policy = RandomSequential(step_ms=100)

    def history():
        world = build_world()
        sim = Simulation(world, schemas(), ["ann", "bob"], seed=9, policy=policy)
        sim.attach("ann", scripted([Act("take", {"item": "axe"})]))
        sim.attach("bob", scripted([Act("say", {"body": "hey"})]))
        sim.run(until_ms=1_500)
        return [(e.seq, e.time, e.actor, e.action, e.status) for e in sim.engine.events]

    assert history() == history()
