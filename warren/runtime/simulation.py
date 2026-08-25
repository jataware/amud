"""In-process simulation coordinator.

Owns the simulated clock and event queue; wakes agents according to a temporal
policy; collects decisions from attached runners; adjudicates through the
kernel engine; executes durative plans, message delivery, and processes on the
sim clock.

Conservative causality is always on: a wake batch never extends past the next
scheduled world event, and all world events at or before a wake time are
applied before observations are built.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from heapq import heappop, heappush
from typing import Any, Callable
import asyncio
import inspect
import itertools
import random

from ..core.actions import Action, ActionSchema, Delivery, Duration, Plan, PlanStep, resolve_effects
from ..core.ctx import Ctx, MechanicsError
from ..core.delta import EMPTY_DELTA, merge_all
from ..core.engine import Engine
from ..core.events import ABORTED, ACCEPTED, Event, PROGRESS, REJECTED, SYSTEM
from ..core.predicates import run_check
from ..core.rng import derive_rng
from ..core.world import World
from .goals import Goal, mission_score, mission_status
from .policies import EventDriven, Policy
from .processes import Process


# ------------------------------------------------------------------ decisions
@dataclass(frozen=True)
class Act:
    name: str
    args: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Sleep:
    ms: int = 1_000


NOOP = None
Decision = Any  # Act | Sleep | None
Runner = Callable[[Any], Decision]


@dataclass(frozen=True)
class RuntimeConfig:
    latencies: dict[str, Duration | int] = field(
        default_factory=lambda: {"local": Duration(200, 500), "radio": Duration(1_200, 3_000)}
    )
    durations: dict[str, Duration | int] = field(default_factory=dict)
    max_recent_events: int = 30
    # wall-clock ceiling for one async runner decision; a slow LLM call times
    # out to a noop instead of freezing every other agent. None disables.
    decision_timeout_s: float | None = 60.0


@dataclass
class WakeRecord:
    """What one agent saw and decided at one wake — the viz/trace unit."""

    time: int
    agent: str
    reason: str
    observation: Any
    decision: dict[str, Any] | None = None
    outcome: str = ""
    remote: dict[str, Any] | None = None   # protocol audit: observation/command ids


@dataclass
class _PlanState:
    agent: str
    action: Action
    schema: ActionSchema
    kind: str  # "engine_step" (default durative) | "plan" (custom steps)
    steps: tuple[PlanStep, ...] = ()
    index: int = 0
    lane: str = "body"


_PRIO_SYSTEM = 0
_PRIO_WAKE = 1


class Simulation:
    def __init__(
        self,
        world: World,
        schemas: dict[str, ActionSchema],
        agent_ids: list[str],
        *,
        seed: int = 0,
        policy: Policy | None = None,
        config: RuntimeConfig | None = None,
        processes: list[Process] = (),
        goals: list[Goal] = (),
        observer: Any = None,
        name: str = "run",
    ):
        self.name = name
        self.seed = seed
        self.engine = Engine(world, schemas, seed=seed)
        self.agent_ids = list(agent_ids)
        self.policy = policy or EventDriven()
        self.config = config or RuntimeConfig()
        self.goals = list(goals)
        self.processes = list(processes)
        self.observer = observer or DefaultObserver()
        self.time = 0

        self._queue: list[tuple[int, int, int, str, dict]] = []
        self._qseq = itertools.count()
        self._policy_seq = itertools.count()
        self._runners: dict[str, Runner] = {}
        self._busy_until: dict[tuple[str, str], int] = {}
        # per-agent mirrors of busy lanes and running plans: observations ask
        # "what am I doing right now" on every wake, which must never scan the
        # whole population's state
        self._busy_by_agent: dict[str, dict[str, int]] = {}
        self._plan_by_lane: dict[tuple[str, str], _PlanState] = {}
        self._sleep_until: dict[str, int] = {}
        self._plans: dict[int, _PlanState] = {}
        self._plan_ids = itertools.count()
        self._inbox: dict[str, list[dict[str, Any]]] = {a: [] for a in self.agent_ids}
        self._event_cursor: dict[str, int] = {a: 0 for a in self.agent_ids}
        self._wake_listeners: list[Callable[[WakeRecord], None]] = []
        self._event_listeners: list[Callable[[Event], None]] = []
        self._flushed_events = 0
        self.telemetry: dict[str, int] = {
            "wakes": 0, "noops": 0, "accepted": 0, "rejected": 0,
            "messages_sent": 0, "messages_delivered": 0, "progress_steps": 0,
            "runner_errors": 0,
        }
        self._runner_faults: dict[str, str] = {}

        seen_processes: set[str] = set()
        for process in self.processes:
            # ticks look processes up by name, so a shared name would silently
            # run the first process's fn for both
            if process.name in seen_processes:
                raise ValueError(f"duplicate process name: {process.name!r}")
            seen_processes.add(process.name)
            self._push(process.first_tick(), _PRIO_SYSTEM, "process", {"name": process.name})
        # a deadline is a scheduled event, not something discovered whenever
        # unrelated activity happens to advance the clock
        for goal in self.goals:
            if goal.deadline_ms is not None:
                self._push(goal.deadline_ms, _PRIO_SYSTEM, "goal_deadline",
                           {"goal": goal.id})
        # goals already satisfied in genesis are complete before the first
        # observation or trace record — never published stale as pending
        self._evaluate_goals()
        self.policy.start(self)

    # ----------------------------------------------------------------- wiring
    @property
    def world(self) -> World:
        return self.engine.world

    def attach(self, agent_id: str, runner: Runner) -> None:
        if agent_id not in self.agent_ids:
            raise KeyError(f"unknown agent: {agent_id!r}")
        self._runners[agent_id] = runner

    def attach_all(self, runners: dict[str, Runner]) -> None:
        for agent_id, runner in runners.items():
            self.attach(agent_id, runner)

    def on_wake(self, listener: Callable[[WakeRecord], None]) -> None:
        self._wake_listeners.append(listener)

    def on_event(self, listener: Callable[[Event], None]) -> None:
        self._event_listeners.append(listener)

    # ------------------------------------------------------------- SimHandle
    def alive_agents(self) -> list[str]:
        return [a for a in self.agent_ids if a in self.world.entities]

    def schedule_wake(self, agent_id: str, time: int, reason: str) -> None:
        if agent_id not in self.world.entities or agent_id not in self._inbox:
            return
        self._push(max(time, self.time), _PRIO_WAKE, "wake", {"agent": agent_id, "reason": reason})

    def policy_rng(self, key: str) -> random.Random:
        return derive_rng(self.seed, "policy", next(self._policy_seq), key)

    # ------------------------------------------------------------------- run
    def mission_status(self) -> str:
        return mission_status(self.goals)

    def mission_score(self) -> float:
        return mission_score(self.goals)

    def run(self, *, until_ms: int | None = None, max_batches: int | None = None) -> str:
        """Drive the simulation to completion (sync runners only, or from
        outside an event loop)."""
        return asyncio.run(self.arun(until_ms=until_ms, max_batches=max_batches))

    async def arun(
        self,
        *,
        until_ms: int | None = None,
        max_batches: int | None = None,
        pace: float | None = None,
    ) -> str:
        """Drive the simulation; decisions within a wake batch are collected
        concurrently, so async runners (LLM calls) overlap.

        ``pace`` couples simulated time to the wall clock for live spectating:
        pace=1.0 runs in real time, pace=8.0 runs eight times faster. ``None``
        (default) runs as fast as possible.
        """
        batches = 0
        wall_start = asyncio.get_event_loop().time() if pace else 0.0
        while self._queue:
            if self.mission_status() != "running":
                break
            if max_batches is not None and batches >= max_batches:
                break
            when, prio, _seq, kind, payload = self._queue[0]
            if until_ms is not None and when > until_ms:
                break
            if pace:
                wall_due = wall_start + (when / 1000.0) / pace
                delay = wall_due - asyncio.get_event_loop().time()
                if delay > 0:
                    await asyncio.sleep(delay)
            if prio == _PRIO_SYSTEM:
                self._drain_system_events(when)
                self._evaluate_goals()
                continue
            batches += await self._run_wake_batch()
        self._flush_events()
        return self.mission_status()

    # ----------------------------------------------------------- batch logic
    async def _run_wake_batch(self) -> int:
        when, _prio, _seq, _kind, first = heappop(self._queue)
        self.time = max(self.time, when)
        window_end = when + max(1, self.policy.window_ms(self, when))
        barrier = min(window_end, self._next_system_time(default=window_end))

        wake_payloads = [first]
        stash = []
        while self._queue:
            entry = heappop(self._queue)
            entry_time, entry_prio = entry[0], entry[1]
            if entry_time >= barrier or entry_prio == _PRIO_SYSTEM:
                stash.append(entry)
                break
            wake_payloads.append(entry[4])
        for entry in stash:
            heappush(self._queue, entry)

        wakes: dict[str, str] = {}
        for payload in wake_payloads:
            agent = payload["agent"]
            reason = payload["reason"]
            if agent not in self.world.entities:
                continue
            sleeping = self._sleep_until.get(agent)
            if reason == "sleep_complete" and payload.get("until") != sleeping:
                # Leftover wake from a superseded sleep: stale whether the
                # agent now sleeps on a new deadline or is already awake
                # (``sleeping is None``). Firing it would spend an inference
                # on nothing and pollute the trace.
                continue
            if sleeping is not None and self.time < sleeping:
                # Asleep. Messages break through; so does the *current*
                # sleep's own completion wake (its deadline stamp matched
                # above — batching may pull it in up to window_ms early).
                # Everything else is swallowed.
                if reason not in ("message", "sleep_complete"):
                    continue
            if agent not in wakes:
                wakes[agent] = reason
        if not wakes:
            return 0

        # observations first (everyone sees the same world state)
        records: dict[str, WakeRecord] = {}
        for agent in sorted(wakes):
            self._sleep_until.pop(agent, None)
            observation = self.observer.build(self, agent, wakes[agent])
            records[agent] = WakeRecord(self.time, agent, wakes[agent], observation)
            self.telemetry["wakes"] += 1

        # decisions — collected concurrently so async runners (LLM calls)
        # overlap within the batch; applied in deterministic agent order
        agents = sorted(wakes)
        decisions = await asyncio.gather(
            *(self._decide(agent, records[agent].observation) for agent in agents)
        )
        instantaneous: list[Action] = []
        for agent, decision in zip(agents, decisions):
            records[agent].decision = _decision_view(decision)
            self._apply_decision(agent, decision, records[agent], instantaneous)
            fault = self._runner_faults.pop(agent, None)
            if fault is not None:
                records[agent].outcome = f"runner_error:{fault}"

        if instantaneous:
            events = self.engine.step(instantaneous, time=self.time)
            self._post_engine_events(events, records)

        self._evaluate_goals()
        self.policy.on_batch_closed(self, self.time)
        for record in records.values():
            for listener in self._wake_listeners:
                listener(record)
        self._flush_events()
        return 1

    async def _decide(self, agent: str, observation: Any) -> Decision:
        """One runner's decision, contained: an exception or timeout in one
        agent's runner becomes that agent's noop (recorded in telemetry and
        the wake outcome) — it must never stall or kill everyone else's
        batch."""
        runner = self._runners.get(agent)
        if runner is None:
            return NOOP
        try:
            result = runner(observation)
            if inspect.isawaitable(result):
                timeout = self.config.decision_timeout_s
                if timeout is not None:
                    result = await asyncio.wait_for(result, timeout)
                else:
                    result = await result
        except asyncio.TimeoutError:
            self.telemetry["runner_errors"] += 1
            self._runner_faults[agent] = "timeout"
            return NOOP
        except Exception as exc:
            self.telemetry["runner_errors"] += 1
            self._runner_faults[agent] = f"{type(exc).__name__}: {exc}"
            return NOOP
        return result

    def _apply_decision(
        self,
        agent: str,
        decision: Decision,
        record: WakeRecord,
        instantaneous: list[Action],
    ) -> None:
        if decision is NOOP or decision is None:
            record.outcome = "noop"
            self.telemetry["noops"] += 1
            self.policy.on_agent_idle(self, agent, self.time, "noop")
            return
        if isinstance(decision, Sleep):
            until = self.time + max(1, decision.ms)
            self._sleep_until[agent] = until
            # deadline-stamped so the batch filter can tell this sleep's own
            # wake apart from leftovers of interrupted sleeps
            self._push(until, _PRIO_WAKE, "wake",
                       {"agent": agent, "reason": "sleep_complete", "until": until})
            record.outcome = f"sleep_until:{until}"
            return
        if not isinstance(decision, Act):
            # a wrong-type decision is a runner fault like any other: contain
            # it as this agent's noop instead of killing the whole batch
            self.telemetry["runner_errors"] += 1
            self._runner_faults[agent] = (
                f"bad_decision:{type(decision).__name__}: expected Act, Sleep, or None")
            record.outcome = "noop"
            self.telemetry["noops"] += 1
            self.policy.on_agent_idle(self, agent, self.time, "noop")
            return

        schema = self.engine.schemas.get(decision.name)
        if schema is None:
            self.engine.log(agent, decision.name, REJECTED, time=self.time,
                            reason="unknown_action", args=decision.args)
            record.outcome = "rejected:unknown_action"
            self.telemetry["rejected"] += 1
            self.policy.on_action_complete(self, agent, self.time, "rejected")
            return

        lane = schema.lane
        busy = self._busy_until.get((agent, lane))
        if busy is not None and busy > self.time:
            self.engine.log(agent, decision.name, REJECTED, time=self.time,
                            reason=f"busy:{lane}:until_{busy}", args=decision.args)
            record.outcome = "rejected:busy"
            self.telemetry["rejected"] += 1
            # Re-waking immediately would spin: the informative moment is when
            # the lane frees, so that's when the agent gets asked again.
            self.schedule_wake(agent, busy, "lane_free")
            return

        action = Action(agent, decision.name, dict(decision.args))
        duration = self._duration_ms(action, schema)
        if schema.plan is None and duration <= 0:
            record.outcome = "submitted"
            instantaneous.append(action)
            return

        # durative path: validate now for fast feedback, execute later
        ctx = self.engine.ctx_for(action, self.time)
        check = schema.check(ctx)
        if check.ok:
            # keep the canonical bindings ("2" -> 2): plan steps and the
            # completion engine.step must see what validation validated
            action.args.update(ctx.args)
        if not check.ok:
            self.engine.log(agent, action.name, REJECTED, time=self.time,
                            reason=check.reason, args=action.args)
            record.outcome = f"rejected:{check.reason}"
            self.telemetry["rejected"] += 1
            self.policy.on_action_complete(self, agent, self.time, "rejected")
            return

        if schema.plan is not None:
            plan = schema.plan(ctx)
            if plan is None or not plan.steps:
                self.engine.log(agent, action.name, REJECTED, time=self.time,
                                reason="no_plan", args=action.args)
                record.outcome = "rejected:no_plan"
                self.telemetry["rejected"] += 1
                self.policy.on_action_complete(self, agent, self.time, "rejected")
                return
            state = _PlanState(agent, action, schema, "plan", tuple(plan.steps), 0, lane)
            total = sum(step.delay_ms for step in plan.steps)
        else:
            state = _PlanState(agent, action, schema, "engine_step", (), 0, lane)
            total = duration

        plan_id = next(self._plan_ids)
        self._plans[plan_id] = state
        self._busy_until[(agent, lane)] = self.time + total
        self._busy_by_agent.setdefault(agent, {})[lane] = self.time + total
        self._plan_by_lane[(agent, lane)] = state
        self.engine.log(agent, action.name, PROGRESS, time=self.time,
                        reason="started", args=action.args)
        first_delay = state.steps[0].delay_ms if state.kind == "plan" else total
        self._push(self.time + first_delay, _PRIO_SYSTEM, "plan_step", {"plan_id": plan_id})
        record.outcome = f"started:{total}ms"

    # -------------------------------------------------------- system events
    def _drain_system_events(self, upto: int) -> None:
        """Apply all system events scheduled at or before ``upto``."""
        while self._queue and self._queue[0][1] == _PRIO_SYSTEM and self._queue[0][0] <= upto:
            when, _prio, _seq, kind, payload = heappop(self._queue)
            self.time = max(self.time, when)
            if kind == "plan_step":
                state = self._plans.get(payload["plan_id"])
                if state is not None and state.kind == "engine_step":
                    # gather every default-durative completion due at this
                    # exact instant so contention groups (and Contest/Lottery
                    # resolvers) adjudicate the whole cohort in one step
                    cohort = [payload["plan_id"]]
                    stash = []
                    while (self._queue and self._queue[0][0] == when
                           and self._queue[0][1] == _PRIO_SYSTEM):
                        entry = heappop(self._queue)
                        peer = (self._plans.get(entry[4]["plan_id"])
                                if entry[3] == "plan_step" else None)
                        if peer is not None and peer.kind == "engine_step":
                            cohort.append(entry[4]["plan_id"])
                        else:
                            stash.append(entry)
                    for entry in stash:
                        heappush(self._queue, entry)
                    self._complete_durative_cohort(cohort)
                else:
                    self._execute_plan_step(payload["plan_id"])
            elif kind == "message":
                self._deliver_message(payload)
            elif kind == "process":
                self._tick_process(payload["name"])
            elif kind == "goal_deadline":
                # the drain loop finishes everything else due at this instant
                # first, so an action completing exactly at the deadline
                # counts; evaluation happens right below, before the flush
                pass
        # goals reflect these events *before* listeners (trace, spectators)
        # see them — a live stream must never publish stale goal state
        self._evaluate_goals()
        self._flush_events()

    def _execute_plan_step(self, plan_id: int) -> None:
        state = self._plans.get(plan_id)
        if state is None:
            return
        agent = state.agent
        if agent not in self.world.entities:
            self._finish_plan(plan_id, notify=False)
            return

        if state.kind == "engine_step":
            self._complete_durative_cohort([plan_id])
            return

        step = state.steps[state.index]
        if step.guard is not None:
            ctx = self.engine.ctx_for(state.action, self.time)
            check = run_check(step.guard, ctx)
            if not check.ok:
                self.engine.log(agent, state.action.name, ABORTED, time=self.time,
                                reason=check.reason, args=state.action.args)
                self._finish_plan(plan_id)
                return
        # each step is one atomic transaction with the same semantics as an
        # ordinary action: scratch evaluation, canonical net delta, single
        # apply, and an abort (not a crash or partial commit) on failure.
        # Note simultaneous *custom* steps stay serialized as independent
        # system events; only default durative completions form engine
        # cohorts (they carry whole actions, steps are fragments).
        ctx = self.engine.ctx_for(state.action, self.time)
        try:
            merged = resolve_effects(step.effects, ctx)
            if not merged.is_empty():
                self.engine.world.apply(merged)
        except (MechanicsError, KeyError, ValueError) as exc:
            self.engine.log(agent, state.action.name, ABORTED, time=self.time,
                            reason=str(exc), args=state.action.args)
            self._finish_plan(plan_id)
            return
        except Exception as exc:
            # World.apply restored the world; an unanticipated exception in a
            # step's effects aborts the plan instead of killing the run
            self.engine.log(agent, state.action.name, ABORTED, time=self.time,
                            reason=f"effect_error:{type(exc).__name__}",
                            args=state.action.args)
            self._finish_plan(plan_id)
            return
        last = state.index == len(state.steps) - 1
        # deltas were applied step-wise above; log the merged result
        event = Event(
            self.engine._next_seq(), self.time, agent, state.action.name,
            ACCEPTED if last else PROGRESS,
            step.label or ("completed" if last else f"step_{state.index}"),
            dict(state.action.args), merged,
        )
        self.engine.events.append(event)
        self.telemetry["progress_steps"] += 1
        if last:
            # the final event is an accepted action like any other: one
            # publication path owns telemetry, Delivery, and policy wakes
            self._finish_plan(plan_id, notify=False)
            self._post_engine_events([event], records=None)
        else:
            state.index += 1
            self._push(self.time + state.steps[state.index].delay_ms, _PRIO_SYSTEM,
                       "plan_step", {"plan_id": plan_id})

    def _complete_durative_cohort(self, plan_ids: list[int]) -> None:
        """Adjudicate all default-durative actions completing at this instant
        in one ``Engine.step`` call, so completion-time contention — including
        schema resolvers — sees the full cohort. One agent finishing on two
        lanes at once (body + voice) is two distinct fully-elapsed actions,
        not a duplicate submission: repeated actors are split into successive
        waves so ``Engine.step``'s duplicate_actor rejection (which guards
        genuinely duplicate proposals) doesn't discard one of them."""
        waves: list[list[Action]] = []
        for plan_id in plan_ids:
            state = self._plans.get(plan_id)
            if state is None:
                continue
            if state.agent not in self.world.entities:
                self._finish_plan(plan_id, notify=False)
                continue
            for wave in waves:
                if all(a.actor != state.agent for a in wave):
                    wave.append(state.action)
                    break
            else:
                waves.append([state.action])
        if not waves:
            return
        events: list[Event] = []
        for wave in waves:
            events.extend(self.engine.step(wave, time=self.time))
        for plan_id in plan_ids:
            self._finish_plan(plan_id, notify=False)
        self._post_engine_events(events, records=None)

    def _finish_plan(self, plan_id: int, *, notify: bool = True) -> None:
        state = self._plans.pop(plan_id, None)
        if state is None:
            return
        # one plan per lane, so finishing (or aborting) always frees the lane —
        # an aborted walk must not leave the agent busy until its planned arrival
        self._busy_until.pop((state.agent, state.lane), None)
        self._busy_by_agent.get(state.agent, {}).pop(state.lane, None)
        if self._plan_by_lane.get((state.agent, state.lane)) is state:
            del self._plan_by_lane[(state.agent, state.lane)]
        if notify and state.agent in self.world.entities:
            self.policy.on_action_complete(self, state.agent, self.time, "completed")

    def _deliver_message(self, payload: dict[str, Any]) -> None:
        recipient = payload["to"]
        if recipient not in self._inbox or recipient not in self.world.entities:
            return
        self._inbox[recipient].append({
            "from": payload["from"],
            "body": payload["body"],
            "sent_at": payload["sent_at"],
            "received_at": self.time,
        })
        self.telemetry["messages_delivered"] += 1
        self.engine.log(payload["from"], "__deliver__", SYSTEM, time=self.time,
                        args={"to": recipient, "body": payload["body"],
                              "sent_at": payload["sent_at"]})
        self.policy.on_message(self, recipient, self.time)

    def _tick_process(self, name: str) -> None:
        process = next((p for p in self.processes if p.name == name), None)
        if process is None:
            return
        if process.stop_when is not None and process.stop_when(self.world):
            return
        rng = derive_rng(self.seed, "process", name, self.time)
        result = process.fn(self.world, self.time, rng)
        actions: list[Action] = []
        for item in _as_iterable(result):
            if isinstance(item, Action):
                actions.append(item)
            elif item is not None and not item.is_empty():
                self.engine.apply_system(f"process:{name}", name, item, time=self.time)
        if actions:
            events = self.engine.step(actions, time=self.time)
            self._post_engine_events(events, records=None)
        self._push(self.time + process.every_ms, _PRIO_SYSTEM, "process", {"name": name})

    # ---------------------------------------------------------- engine glue
    def _post_engine_events(self, events: list[Event], records: dict[str, WakeRecord] | None) -> None:
        for event in events:
            if records is not None and event.actor in records and records[event.actor].outcome == "submitted":
                records[event.actor].outcome = f"{event.status}:{event.reason}" if event.reason else event.status
            if event.status == ACCEPTED:
                self.telemetry["accepted"] += 1
                schema = self.engine.schemas.get(event.action)
                if schema is not None and schema.delivers is not None:
                    self._send_messages(event, schema.delivers)
            elif event.status == REJECTED:
                self.telemetry["rejected"] += 1
            if event.actor in self._inbox and event.status in (ACCEPTED, REJECTED):
                self.policy.on_action_complete(self, event.actor, self.time, event.status)

    def _send_messages(self, event: Event, delivery: Delivery) -> None:
        ctx = Ctx(self.world, event.actor, dict(event.args), self.time,
                  derive_rng(self.seed, "msgctx", event.seq))
        if delivery.recipients is not None:
            recipients = list(delivery.recipients(ctx))
        elif delivery.to_param and delivery.to_param in event.args:
            recipients = [str(event.args[delivery.to_param])]
        else:
            recipients = [e.id for e in self.world.colocated(event.actor) if e.id in self._inbox]
        body = event.args.get(delivery.body_param)
        latency_spec = self.config.latencies.get(delivery.latency_class, 0)
        for recipient in sorted(set(recipients)):
            if recipient not in self._inbox or recipient == event.actor:
                continue
            rng = derive_rng(self.seed, "msg", event.seq, recipient)
            latency = latency_spec.sample(rng) if isinstance(latency_spec, Duration) else int(latency_spec)
            self.telemetry["messages_sent"] += 1
            self._push(self.time + latency, _PRIO_SYSTEM, "message", {
                "from": event.actor, "to": recipient, "body": body, "sent_at": self.time,
            })

    # -------------------------------------------------------------- helpers
    def consume_inbox(self, agent_id: str) -> list[dict[str, Any]]:
        messages = self._inbox.get(agent_id, [])
        self._inbox[agent_id] = []
        return messages

    def events_for_observation(self, agent_id: str) -> tuple[list[Event], int]:
        """(events since this agent last observed, count clipped by the cap).
        The event log is append-only in seq order, so the cursor is a binary
        search — never a scan of the full history (which grows with
        population × time). The clipped count lets observations surface the
        truncation instead of dropping older events silently."""
        from bisect import bisect_left

        events = self.engine.events
        cursor = self._event_cursor.get(agent_id, 0)
        start = bisect_left(events, cursor, key=lambda e: e.seq)
        self._event_cursor[agent_id] = events[-1].seq + 1 if events else 0
        keep_from = max(start, len(events) - self.config.max_recent_events)
        return events[keep_from:], keep_from - start

    def busy_info(self, agent_id: str) -> list[dict[str, Any]]:
        """The agent's occupied lanes right now: what they're doing and until
        when. Observations surface this so a mid-walk agent woken by a message
        knows it can't take another body action yet."""
        info = []
        for lane, until in self._busy_by_agent.get(agent_id, {}).items():
            if until <= self.time:
                continue
            entry: dict[str, Any] = {"lane": lane, "until_ms": until}
            state = self._plan_by_lane.get((agent_id, lane))
            if state is not None:
                entry["action"] = state.action.name
                entry["args"] = dict(state.action.args)
            info.append(entry)
        return sorted(info, key=lambda e: e["lane"])

    def _duration_ms(self, action: Action, schema: ActionSchema) -> int:
        override = self.config.durations.get(action.name)
        spec = override if override is not None else schema.duration
        if spec is None:
            return 0
        if isinstance(spec, int):
            return spec
        return spec.sample(derive_rng(self.seed, "dur", self.time, action.actor, action.name))

    def _evaluate_goals(self) -> None:
        for goal in self.goals:
            goal.evaluate(self.world, self.time)

    def _next_system_time(self, *, default: int) -> int:
        for when, prio, _seq, _kind, _payload in sorted(self._queue):
            if prio == _PRIO_SYSTEM:
                return when
        return default

    def _push(self, time: int, prio: int, kind: str, payload: dict[str, Any]) -> None:
        heappush(self._queue, (max(0, int(time)), prio, next(self._qseq), kind, payload))

    def _flush_events(self) -> None:
        if not self._event_listeners:
            self._flushed_events = len(self.engine.events)
            return
        while self._flushed_events < len(self.engine.events):
            event = self.engine.events[self._flushed_events]
            self._flushed_events += 1
            for listener in self._event_listeners:
                listener(event)


class DefaultObserver:
    """Minimal observation: identity, place, colocated ids, tools, messages.
    The perception layer replaces this with the real one."""

    def build(self, sim: Simulation, agent_id: str, reason: str) -> dict[str, Any]:
        from ..core.actions import tools_for

        world = sim.world
        place = world.place_of(agent_id)
        busy = sim.busy_info(agent_id)
        return {
            "agent": agent_id,
            "time": sim.time,
            "reason": reason,
            "place": place,
            "busy": busy,
            "you": {"id": agent_id,
                    "state": {k: v for k, v in sorted(world.get(agent_id).state.items())
                              if not k.startswith("_")}},
            "visible": [e.id for e in world.colocated(agent_id)],
            "inventory": [e.id for e in world.held_by(agent_id)],
            "exits": [r.dst for r in world.adjacent_places(place)] if place else [],
            "messages": sim.consume_inbox(agent_id),
            "goals": [g.agent_view() for g in sim.goals if g.visible_to(agent_id)],
            "tools": tools_for(sim.engine.schemas, world, agent_id, time=sim.time, seed=sim.seed,
                               skip_lanes=frozenset(b["lane"] for b in busy)),
        }


def _decision_view(decision: Decision) -> dict[str, Any] | None:
    if decision is None:
        return {"kind": "noop"}
    if isinstance(decision, Sleep):
        return {"kind": "sleep", "ms": decision.ms}
    if isinstance(decision, Act):
        return {"kind": "act", "name": decision.name, "args": dict(decision.args)}
    return {"kind": repr(decision)}


def _as_iterable(result: Any):
    if result is None:
        return ()
    if isinstance(result, (list, tuple)):
        return result
    return (result,)
