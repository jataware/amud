"""Remote mailbox semantics, independent of any transport.

The reviewer's matrix: duplicate submission, reconnect/redelivery, stale
observations, two agents in one batch, invalid payloads, timeout and
cancellation, durative actions and terminal runs.
"""
import asyncio

import pytest

from warren.core import Entity, Relation, World
from warren.protocol import Command
from warren.protocol.models import ACCEPTED, DUPLICATE, EXPIRED, REJECTED, STALE
from warren.remote import (
    AgentMailbox,
    RemoteRunner,
    RunEnded,
    envelope_factory_for,
    install_outcome_bridge,
)
from warren.runtime import Act, RuntimeConfig, Simulation
from warren.runtime.simulation import Sleep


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
    from warren.core import ActionSchema, Duration, EntityParam, PlaceAt, PlaceParam, Take, Unheld

    return {
        "move": ActionSchema("move", params={"to": PlaceParam(scope="adjacent")},
                             effects=[PlaceAt("actor", "$to")], duration=Duration(1_000)),
        "take": ActionSchema("take", params={"item": EntityParam(kind="item", scope="colocated")},
                             require=[Unheld("$item")], effects=[Take("$item")]),
    }


def remote_sim(agents=("ann",), *, timeout=5.0):
    sim = Simulation(build_world(), schemas(), ["ann", "bob"],
                     config=RuntimeConfig(decision_timeout_s=timeout))
    mailboxes = {}
    for agent in agents:
        mailbox = AgentMailbox("run-t", agent, action_names=set(sim.engine.schemas))
        sim.attach(agent, RemoteRunner(
            mailbox, envelope_factory=envelope_factory_for("run-t", agent)))
        mailboxes[agent] = mailbox
    install_outcome_bridge(sim, mailboxes)
    return sim, mailboxes


async def drive(sim, mailboxes, script, *, until_ms=10_000):
    """Run the sim while a fake client answers envelopes via `script(env)`."""

    async def client(agent, mailbox):
        cursor = -1
        try:
            while True:
                envelope = await mailbox.next_envelope(cursor, wait_s=5.0)
                if envelope is None:
                    return
                cursor = envelope.seq
                command = script(envelope)
                if command is not None:
                    mailbox.submit(command)
        except RunEnded:
            return

    clients = [asyncio.create_task(client(a, m)) for a, m in mailboxes.items()]
    status = await sim.arun(until_ms=until_ms)
    for mailbox in mailboxes.values():
        mailbox.close()
    await asyncio.gather(*clients)
    return status


def test_accept_then_duplicate_replays_receipt():
    async def main():
        sim, boxes = remote_sim()
        box = boxes["ann"]
        seen = {}

        def script(env):
            seen.setdefault("env", env)
            return Command(command_id="c-1", observation_id=env.observation_id,
                           action="take", args={"item": "axe"}) if env.seq == 0 else None

        await drive(sim, boxes, script, until_ms=3_000)
        assert sim.world.holder_of("axe") == "ann"
        first = box.receipt("c-1")
        assert first.status == ACCEPTED
        assert first.outcome != "pending"     # outcome bridged from the wake
        # duplicate resubmission (e.g. client retry after crash): replayed
        dup = box.submit(Command(command_id="c-1",
                                 observation_id=seen["env"].observation_id,
                                 action="take", args={"item": "axe"}))
        assert dup.status == DUPLICATE
        assert dup.outcome == first.outcome
        # and no second action ever entered the engine
        takes = [e for e in sim.engine.events if e.action == "take"]
        assert len([e for e in takes if e.status == "accepted"]) == 1

    asyncio.run(main())


def test_reconnect_redelivers_outstanding_envelope():
    async def main():
        sim, boxes = remote_sim()
        box = boxes["ann"]

        async def run():
            return await sim.arun(until_ms=2_000)

        task = asyncio.create_task(run())
        first = await box.next_envelope(-1, wait_s=2.0)
        assert first is not None
        # client "crashes" without answering, reconnects with a stale cursor:
        # the same unanswered envelope is redelivered
        again = await box.next_envelope(-1, wait_s=0.5)
        assert again is not None and again.observation_id == first.observation_id
        box.submit(Command(command_id="c-r", observation_id=first.observation_id, noop=True))
        await task

    asyncio.run(main())


def test_command_for_superseded_observation_is_stale():
    async def main():
        sim, boxes = remote_sim()
        box = boxes["ann"]
        task = asyncio.create_task(sim.arun(until_ms=6_000))
        env0 = await box.next_envelope(-1, wait_s=2.0)
        box.submit(Command(command_id="c-0", observation_id=env0.observation_id,
                           sleep_ms=500))
        env1 = await box.next_envelope(env0.seq, wait_s=3.0)
        assert env1 is not None and env1.seq > env0.seq
        late = box.submit(Command(command_id="c-late",
                                  observation_id=env0.observation_id, noop=True))
        assert late.status == STALE
        box.submit(Command(command_id="c-1", observation_id=env1.observation_id, noop=True))
        await task

    asyncio.run(main())


def test_two_remote_agents_decide_in_one_batch():
    async def main():
        sim, boxes = remote_sim(agents=("ann", "bob"))
        answered = []

        def script(env):
            answered.append(env.agent_id)
            if env.agent_id == "ann" and env.seq == 0:
                return Command(command_id=f"c-{env.agent_id}-{env.seq}",
                               observation_id=env.observation_id,
                               action="take", args={"item": "axe"})
            return Command(command_id=f"c-{env.agent_id}-{env.seq}",
                           observation_id=env.observation_id, noop=True)

        await drive(sim, boxes, script, until_ms=2_000)
        assert {"ann", "bob"} <= set(answered)
        assert sim.world.holder_of("axe") == "ann"

    asyncio.run(main())


def test_invalid_payloads_reject_without_consuming_observation():
    async def main():
        sim, boxes = remote_sim()
        box = boxes["ann"]
        task = asyncio.create_task(sim.arun(until_ms=2_000))
        env = await box.next_envelope(-1, wait_s=2.0)
        bad = [
            Command(command_id="b-1", observation_id=env.observation_id,
                    action="fly", args={}),                        # unknown action
            Command(command_id="b-2", observation_id=env.observation_id,
                    action="take", sleep_ms=100),                  # two decision forms
            Command(command_id="b-3", observation_id=env.observation_id,
                    sleep_ms=-5),                                  # bad sleep
            Command(command_id="b-4", observation_id="ann#999", noop=True),  # unknown obs
        ]
        for command in bad:
            assert box.submit(command).status == REJECTED
        # the observation is still answerable after all those rejections
        ok = box.submit(Command(command_id="ok", observation_id=env.observation_id,
                                noop=True))
        assert ok.status == ACCEPTED
        await task

    asyncio.run(main())


def test_timeout_expires_observation_and_engine_noops():
    async def main():
        sim, boxes = remote_sim(timeout=0.15)
        box = boxes["ann"]
        task = asyncio.create_task(sim.arun(until_ms=1_500))
        env = await box.next_envelope(-1, wait_s=2.0)
        await asyncio.sleep(0.4)   # let the decision deadline pass
        late = box.submit(Command(command_id="c-late",
                                  observation_id=env.observation_id, noop=True))
        assert late.status == EXPIRED
        await task
        assert sim.telemetry["runner_errors"] >= 1   # timeout recorded

    asyncio.run(main())


def test_submit_during_expiry_race_is_expired_and_commits_nothing():
    """The engine's decision timeout cancels the decision future
    *synchronously*; ``expire_outstanding`` only runs when the runner task
    later resumes. A submit landing in that window must judge EXPIRED and
    commit nothing — never hand out an ``accepted`` receipt for a wake the
    engine is recording as a timeout noop (and never 500 on set_result)."""
    async def main():
        mailbox = AgentMailbox("run-t", "ann", action_names={"move"})
        env = envelope_factory_for("run-t", "ann")({"time": 0, "text": "hi"},
                                                   mailbox.next_seq())
        mailbox.publish(env)
        # drive the race deterministically: this is exactly what
        # asyncio.wait_for's timeout callback does before the runner resumes
        mailbox._decision.cancel()
        assert mailbox.outstanding is not None      # expire hasn't run yet

        receipt = mailbox.submit(Command(command_id="c-race",
                                         observation_id=env.observation_id,
                                         action="move", args={"to": "field"}))
        assert receipt.status == EXPIRED
        # nothing committed on the expired path
        assert mailbox.last_answer is None
        assert mailbox._closed_observations.get(env.observation_id) != "answered"
        assert mailbox.outstanding is not None      # expire_outstanding's job

        # the runner resumes and expires the observation; a client retry of
        # the same command_id stays expired — never duplicate-of-accepted
        mailbox.expire_outstanding()
        retry = mailbox.submit(Command(command_id="c-race",
                                       observation_id=env.observation_id,
                                       action="move", args={"to": "field"}))
        assert retry.status == EXPIRED

    asyncio.run(main())


def test_retry_of_rejected_command_is_rejudged_not_replayed():
    """Exactly-once applies to acceptance: a rejected verdict does not occupy
    its command_id. A client whose rejected response was lost in transit can
    retry (even with a corrected payload) under the same id and be judged
    against current state instead of wedging on duplicate-of-rejected."""
    async def main():
        mailbox = AgentMailbox("run-t", "ann", action_names={"move"})
        env = envelope_factory_for("run-t", "ann")({"time": 0},
                                                   mailbox.next_seq())
        mailbox.publish(env)

        first = mailbox.submit(Command(command_id="cmd-ann#0",
                                       observation_id=env.observation_id,
                                       action="bogus"))
        assert first.status == REJECTED
        assert mailbox.receipt("cmd-ann#0").status == REJECTED  # still pollable

        # response lost; reconnected client retries the same command_id
        retry = mailbox.submit(Command(command_id="cmd-ann#0",
                                       observation_id=env.observation_id,
                                       action="move", args={"to": "field"}))
        assert retry.status == ACCEPTED
        assert mailbox.outstanding is None          # observation consumed

        # once accepted, the id IS occupied: a further retry replays duplicate
        dup = mailbox.submit(Command(command_id="cmd-ann#0",
                                     observation_id=env.observation_id,
                                     action="move", args={"to": "field"}))
        assert dup.status == DUPLICATE
        assert dup.detail == "original status: accepted"

    asyncio.run(main())


def test_type_confused_payloads_are_rejected_not_errors():
    """A string sleep_ms or a non-string action must yield a teaching
    ``rejected`` receipt (recorded normally for receipt polling), never an
    unhandled TypeError (an HTTP 500 at the transport)."""
    async def main():
        mailbox = AgentMailbox("run-t", "ann", action_names={"move"})
        env = envelope_factory_for("run-t", "ann")({"time": 0},
                                                   mailbox.next_seq())
        mailbox.publish(env)

        bad_sleep = mailbox.submit(Command(command_id="t-1",
                                           observation_id=env.observation_id,
                                           sleep_ms="500"))
        assert bad_sleep.status == REJECTED
        assert "integer" in bad_sleep.detail
        bad_action = mailbox.submit(Command(command_id="t-2",
                                            observation_id=env.observation_id,
                                            action=42))
        assert bad_action.status == REJECTED
        assert "string" in bad_action.detail
        bool_sleep = mailbox.submit(Command(command_id="t-3",
                                            observation_id=env.observation_id,
                                            sleep_ms=True))
        assert bool_sleep.status == REJECTED
        # recorded normally: receipt polls see the rejection
        assert mailbox.receipt("t-1").status == REJECTED
        # and the observation is still answerable
        ok = mailbox.submit(Command(command_id="t-ok",
                                    observation_id=env.observation_id, noop=True))
        assert ok.status == ACCEPTED

    asyncio.run(main())


def test_closure_status_outranks_payload_validation():
    """Protocol taxonomy: a malformed command answering an expired
    observation reports ``expired``, not ``rejected`` — closure status is
    judged before payload validation. The expiry detail carries why the
    observation closed (decision deadline vs. run ended)."""
    async def main():
        mailbox = AgentMailbox("run-t", "ann", action_names={"move"})
        factory = envelope_factory_for("run-t", "ann")
        env0 = factory({"time": 0}, mailbox.next_seq())
        mailbox.publish(env0)
        mailbox.expire_outstanding()                 # reason: deadline
        malformed = mailbox.submit(Command(command_id="x-1",
                                           observation_id=env0.observation_id,
                                           action="bogus", sleep_ms=-3))
        assert malformed.status == EXPIRED
        assert malformed.detail == "observation deadline passed"

        env1 = factory({"time": 1}, mailbox.next_seq())
        mailbox.publish(env1)
        mailbox.close()                              # reason: run_ended
        late = mailbox.submit(Command(command_id="x-2",
                                      observation_id=env1.observation_id,
                                      action="bogus"))
        assert late.status == EXPIRED
        assert late.detail == "run ended before a decision"

        # superseded also outranks malformed
        assert mailbox._closed_observations[env0.observation_id] == "expired"

    asyncio.run(main())


def test_durative_action_and_terminal_run():
    async def main():
        sim, boxes = remote_sim()
        box = boxes["ann"]
        moved = {}

        def script(env):
            if env.seq == 0:
                return Command(command_id="c-m", observation_id=env.observation_id,
                               action="move", args={"to": "field"})
            moved.setdefault("busy", env.observation.get("busy"))
            return Command(command_id=f"c-{env.seq}", observation_id=env.observation_id,
                           noop=True)

        await drive(sim, boxes, script, until_ms=4_000)
        assert sim.world.place_of("ann") == "field"
        receipt = box.receipt("c-m")
        assert receipt.status == ACCEPTED
        assert receipt.outcome.startswith("started")   # durative: engine took it
        # after close(), waiters see the terminal state
        with pytest.raises(RunEnded):
            await box.next_envelope(999, wait_s=0.1)

    asyncio.run(main())
