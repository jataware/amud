"""Action schemas.

An action schema declares, in one place:
- typed ``params`` (validation + affordance enumeration + tool schema),
- ``require`` predicates over the full binding,
- ``effects`` (which also auto-derive write-loci; ``extra_loci`` adds
  contention edges the effects alone don't express),
- optional ``resolver`` for joint adjudication of contending proposals,
- optional ``duration``/``plan`` for durative execution by the runtime,
- optional ``delivers`` marking it as a message send,
- ``describe`` — the agent-facing description template.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from itertools import product
from typing import Any, Callable
import random

from .ctx import Check, Ctx, MechanicsError, OK, as_check
from .delta import Delta, EMPTY_DELTA, merge_all, canonicalize
from .effects import Effect, effect_delta, effect_loci
from .params import Param
from .predicates import Requirement, check_all
from .rng import derive_rng
from .world import World


@dataclass(frozen=True)
class Action:
    """A proposed state transition submitted by an actor."""

    actor: str
    name: str
    args: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Duration:
    """Simulated duration in ms; a range samples deterministically."""

    low: int
    high: int | None = None

    def sample(self, rng: random.Random) -> int:
        if self.high is None or self.high <= self.low:
            return self.low
        return rng.randint(self.low, self.high)


@dataclass(frozen=True)
class Delivery:
    """Marks an action as a message send the runtime should deliver.

    Recipients: ``recipients(ctx) -> [agent_id]`` when given; otherwise the
    entity named by ``to_param``; otherwise all colocated agents (a shout).
    """

    to_param: str = "to"
    body_param: str = "body"
    latency_class: str = "local"  # key into RuntimeConfig.latencies
    recipients: Callable[["Ctx"], list[str]] | None = None


@dataclass(frozen=True)
class PlanStep:
    """One timed step of a durative plan. ``guard`` is re-checked when the
    step comes due; failure aborts the remainder of the plan."""

    delay_ms: int
    effects: tuple[Effect, ...] = ()
    guard: Requirement | None = None
    label: str = ""


@dataclass(frozen=True)
class Plan:
    steps: tuple[PlanStep, ...]


@dataclass
class ActionSchema:
    name: str
    params: dict[str, Param] = field(default_factory=dict)
    require: list[Requirement] = field(default_factory=list)
    effects: list[Effect] = field(default_factory=list)
    extra_loci: list[Callable[[Ctx], set[tuple]]] = field(default_factory=list)
    resolver: Any | None = None  # GroupResolver
    duration: Duration | int | None = None
    plan: Callable[[Ctx], Plan | None] | None = None
    delivers: Delivery | None = None
    describe: str = ""
    lane: str = "body"
    hidden: bool = False  # not advertised in observations (system verbs)

    # ------------------------------------------------------------- validate
    def validate_args(self, ctx: Ctx) -> Check:
        for name, spec in self.params.items():
            if name not in ctx.args:
                if spec.required:
                    return Check(False, f"missing_arg:{name}")
                continue
            result = spec.validate(ctx, ctx.args[name])
            if not result.ok:
                return Check(False, f"{name}:{result.reason}" if result.reason else f"invalid_arg:{name}")
            # bind the canonical value: effects must never see the raw form
            ctx.args[name] = spec.parse(ctx.args[name])
        unknown = set(ctx.args) - set(self.params)
        if unknown:
            return Check(False, f"unknown_args:{','.join(sorted(unknown))}")
        return OK

    def check(self, ctx: Ctx) -> Check:
        result = self.validate_args(ctx)
        if not result.ok:
            return result
        return check_all(self.require, ctx)

    # ---------------------------------------------------------------- loci
    def write_loci(self, ctx: Ctx) -> set[tuple]:
        loci: set[tuple] = set()
        for effect in self.effects:
            loci |= effect_loci(effect, ctx)
        for provider in self.extra_loci:
            loci |= set(provider(ctx))
        return loci

    # ------------------------------------------------------------- resolve
    def resolve(self, ctx: Ctx) -> Delta:
        """Compute the merged delta of all effects. Sequential effects see
        earlier effects' writes; computed atomically before touching the real
        world."""
        return resolve_effects(tuple(self.effects), ctx)

    def duration_ms(self, ctx: Ctx, override: "Duration | int | None" = None) -> int:
        duration = override if override is not None else self.duration
        if duration is None:
            return 0
        if isinstance(duration, int):
            return duration
        return duration.sample(ctx.rng)

    # ---------------------------------------------------- observation-facing
    def description_for(self, args: dict[str, Any]) -> str:
        if not self.describe:
            return self.name
        try:
            return self.describe.format(**{**args, "actor": ""})
        except (KeyError, IndexError):
            return self.describe

    def tool_view(
        self,
        world: World,
        actor: str,
        *,
        time: int = 0,
        seed: int = 0,
        cap_choices: int = 24,
        cap_suggestions: int = 10,
    ) -> dict[str, Any] | None:
        """The parameterized tool this action presents to an agent, or None
        if it is currently unavailable.

        The contract: everything shown is honest. Actions whose
        argument-independent requirements already fail are hidden; when the
        binding space was enumerated exhaustively, ``choices`` contains only
        values that appear in some valid binding; descriptions never leak raw
        ``{placeholder}`` templates.
        """
        if self.hidden:
            return None
        ctx = Ctx(world, actor, {}, time, derive_rng(seed, "afford", actor, self.name))
        full_domains: dict[str, list[Any] | None] = {}
        for name, spec in self.params.items():
            try:
                domain = spec.domain(ctx)
            except (KeyError, ValueError, MechanicsError):
                domain = []
            if domain is not None and not domain and spec.required:
                return None
            full_domains[name] = domain

        suggestions: list[dict[str, Any]] = []
        exhaustive = False
        _OMIT = object()
        # enumerable iff every *required* param is finite; optional unbounded
        # params (e.g. collect's `amount`) enumerate as omitted, and optional
        # finite params enumerate both omission and each choice
        enumerable = all(full_domains[name] is not None or not spec.required
                         for name, spec in self.params.items())
        if enumerable:
            axes: dict[str, list[Any]] = {}
            for name, spec in self.params.items():
                domain = full_domains[name]
                if domain is None:
                    continue  # optional free-form: suggest without it
                axes[name] = list(domain) if spec.required else [_OMIT, *domain]
            combos = 1
            for axis in axes.values():
                combos *= max(1, len(axis))
            if combos <= 200:
                exhaustive = True
                names = sorted(axes)
                for values in product(*(axes[n] for n in names)):
                    args = {n: v for n, v in zip(names, values) if v is not _OMIT}
                    trial = Ctx(world, actor, args, time, derive_rng(seed, "afford", actor, self.name))
                    if self.check(trial).ok:
                        suggestions.append(args)
                        if len(suggestions) >= cap_suggestions:
                            exhaustive = False  # stopped early; can't prune
                            break
                if not suggestions:
                    return None  # enumerable action with no valid binding right now
        else:
            # can't enumerate bindings, but argument-independent requirements
            # (e.g. "you hold a radio") can still be judged — a hard failure
            # without any bindings means the action is simply unavailable
            for requirement in self.require:
                try:
                    outcome = (requirement.check(ctx) if hasattr(requirement, "check")
                               else requirement(ctx))
                except Exception:
                    continue  # needs argument bindings; can't pre-judge
                if not as_check(outcome).ok:
                    return None

        params_view: dict[str, Any] = {}
        for name, spec in self.params.items():
            entry = dict(spec.schema())
            domain = full_domains[name]
            if domain is not None:
                if exhaustive:
                    # only values proven to appear in some valid binding —
                    # never advertise an id the actor can't actually use
                    valid = [v for v in domain
                             if any(s.get(name) == v for s in suggestions)]
                    entry["choices"] = valid[:cap_choices]
                else:
                    entry["choices"] = list(domain[:cap_choices])
            if not spec.required:
                entry["optional"] = True
            params_view[name] = entry

        tool: dict[str, Any] = {"action": self.name, "params": params_view}
        if self.describe:
            try:
                tool["description"] = self.describe.format(
                    **{name: f"the {name}" for name in self.params}, actor="")
            except (KeyError, IndexError):
                tool["description"] = self.describe
        if suggestions:
            tool["suggestions"] = suggestions
        return tool


def resolve_effects(effects: tuple, ctx: Ctx) -> Delta:
    """The one effect-transaction primitive: evaluate an authored effect
    sequence against a scratch clone (so a failure in effect N can't leave
    effects 1..N-1 half-applied), then canonicalize one net delta that honors
    the sequence and replays identically. Used by ordinary actions, durative
    completions, and custom plan steps alike."""
    if not effects:
        return EMPTY_DELTA
    if len(effects) == 1:
        return effect_delta(effects[0], ctx)
    scratch = ctx.world.clone()
    scratch_ctx = Ctx(scratch, ctx.actor, ctx.args, ctx.time, ctx.rng)
    deltas = []
    for effect in effects:
        delta = effect_delta(effect, scratch_ctx)
        if not delta.is_empty():
            scratch.apply(delta)
            deltas.append(delta)
    return canonicalize(merge_all(deltas), ctx.world, scratch)


def tools_for(
    schemas: dict[str, ActionSchema],
    world: World,
    actor: str,
    *,
    time: int = 0,
    seed: int = 0,
    skip_lanes: frozenset[str] = frozenset(),
) -> list[dict[str, Any]]:
    """Enumerate takeable actions. ``skip_lanes`` drops actions whose lane is
    currently occupied — an agent mid-walk must not be offered another
    body action it can only get rejected for."""
    tools = []
    for name in sorted(schemas):
        if schemas[name].lane in skip_lanes:
            continue
        view = schemas[name].tool_view(world, actor, time=time, seed=seed)
        if view is not None:
            tools.append(view)
    return tools


# --------------------------------------------------------------- resolvers
@dataclass(frozen=True)
class Outcome:
    action: Action
    accepted: bool
    reason: str = ""
    delta: Delta = EMPTY_DELTA


class GroupResolver:  # pragma: no cover - interface
    def resolve_group(
        self,
        proposals: list[tuple[Action, ActionSchema, Ctx]],
        world: World,
        rng: random.Random,
    ) -> list[Outcome]:
        raise NotImplementedError


@dataclass(frozen=True)
class Contest(GroupResolver):
    """Highest score wins; everyone else is rejected. Score is a value
    expression evaluated in each proposer's context (plus optional noise)."""

    score: Any = 1
    noise: float = 0.0
    loss_reason: str = "lost_contest"

    def resolve_group(self, proposals, world, rng):
        outcomes: list[Outcome] = []
        candidates = []
        for action, schema, ctx in sorted(proposals, key=lambda p: p[0].actor):
            check = schema.check(ctx)
            if not check.ok:
                outcomes.append(Outcome(action, False, check.reason))
                continue
            score = float(ctx.value(self.score))
            if self.noise:
                score += rng.gauss(0, self.noise)
            candidates.append((score, action, schema, ctx))
        if candidates:
            winner = max(candidates, key=lambda c: (c[0], c[1].actor))
            for _score, action, schema, ctx in candidates:
                if action.actor == winner[1].actor:
                    outcomes.append(Outcome(action, True, delta=schema.resolve(ctx)))
                else:
                    outcomes.append(Outcome(action, False, self.loss_reason))
        return sorted(outcomes, key=lambda o: o.action.actor)


@dataclass(frozen=True)
class Lottery(GroupResolver):
    """One uniformly random valid proposal wins."""

    loss_reason: str = "lost_lottery"

    def resolve_group(self, proposals, world, rng):
        outcomes: list[Outcome] = []
        candidates = []
        for action, schema, ctx in sorted(proposals, key=lambda p: p[0].actor):
            check = schema.check(ctx)
            if not check.ok:
                outcomes.append(Outcome(action, False, check.reason))
            else:
                candidates.append((action, schema, ctx))
        if candidates:
            winner = rng.choice(candidates)
            for action, schema, ctx in candidates:
                if action is winner[0]:
                    outcomes.append(Outcome(action, True, delta=schema.resolve(ctx)))
                else:
                    outcomes.append(Outcome(action, False, self.loss_reason))
        return sorted(outcomes, key=lambda o: o.action.actor)
