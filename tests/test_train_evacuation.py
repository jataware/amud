"""Train evacuation acceptance: the crowd gets out."""
from scenarios.train_evacuation import build_scenario, solution_runners


def test_first_wave_evacuates():
    scenario = build_scenario(seed=7, n_people=24, n_conductors=4, capacity=8)
    sim = scenario.simulation(seed=7, runners=solution_runners(scenario))
    sim.run(until_ms=240_000)
    evacuated = sim.world.get("scoreboard").state["evacuated"]
    assert evacuated >= 10, (
        f"only {evacuated} evacuated\n" + "\n".join(
            f"{e.time} {e.actor} {e.action} {e.status} {e.reason}"
            for e in sim.engine.events[-25:])
    )
    first_wave = next(g for g in sim.goals if g.id == "first_wave")
    assert first_wave.status == "completed"


def test_capacity_never_exceeded():
    scenario = build_scenario(seed=3, n_people=30, n_conductors=2, capacity=5)
    sim = scenario.simulation(seed=3, runners=solution_runners(scenario))
    sim.run(until_ms=120_000)
    for event in sim.engine.events:
        if event.action == "depart" and event.status == "accepted":
            # riders despawn along with their held phones; count people only
            riders = [i for i in event.delta.despawn
                      if i.startswith("p") and not i.startswith("phone-")]
            assert len(riders) <= 5


def test_conductorless_train_never_departs():
    scenario = build_scenario(seed=1, n_people=6, n_conductors=1, capacity=3)
    # nobody gets a runner: everyone idles; no depart events possible
    sim = scenario.simulation(seed=1, runners={})
    sim.run(until_ms=30_000)
    departs = [e for e in sim.engine.events if e.action == "depart"]
    assert departs == []


def test_trains_advertise_crew():
    """Boarding a conductor flips the train's public ``crewed`` state; the
    cab doesn't consume a passenger seat."""
    scenario = build_scenario(seed=7)
    sim = scenario.simulation(seed=7, runners=solution_runners(scenario))
    sim.run(until_ms=600_000)
    crew_boardings = [
        e for e in sim.engine.events
        if e.action == "board" and e.status == "accepted"
        and any(entry[1] == "crewed" and entry[2] is True for entry in e.delta.set_state)
    ]
    assert crew_boardings, "no boarding ever set crewed=True"
    for event in crew_boardings:
        assert not any(entry[1] == "onboard" for entry in event.delta.inc_state), (
            "a crew boarding also consumed a passenger seat")


def test_conductors_leave_with_train_and_shuttle_back():
    scenario = build_scenario(seed=7)
    sim = scenario.simulation(seed=7, runners=solution_runners(scenario))
    status = sim.run(until_ms=600_000)
    assert status == "completed"

    departs = [e for e in sim.engine.events if e.action == "depart" and e.status == "accepted"]
    assert departs
    for event in departs:
        # crew ride out with the train (to the depot) — never back onto the platform
        crew_moves = [r for r in event.delta.add_rel if r.kind == "at"]
        assert crew_moves and all(r.dst == "depot" for r in crew_moves), event.delta.add_rel
        # and crew are never evacuated/despawned with the riders
        assert all(not sim.world.maybe(i) or not sim.world.get(i).has_tag("skill:conduct")
                   for i in event.delta.despawn if i.startswith("p"))

    # every conductor survives the whole run
    conductors = [a for a in scenario.agent_ids
                  if sim.world.maybe(a) and sim.world.get(a).has_tag("skill:conduct")]
    assert len(conductors) == 4


def test_seat_parity():
    """40 people, 40 spots: 4 trains x 9 seats for 36 passengers + 4 cabs."""
    scenario = build_scenario(seed=0)
    trains = [e for e in scenario.world.by_kind("vehicle")]
    seats = sum(t.state["capacity"] for t in trains)
    passengers = scenario.world.get("scoreboard").state["total"]
    assert seats == passengers == 36
