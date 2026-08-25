"""Deterministic adjudication kernel.

``Engine.step`` turns a batch of simultaneous action proposals into events:

1. validate each proposal (typed params, then requirements)
2. compute write-loci, group proposals whose loci overlap (union-find)
3. within a group: schema-owned resolvers adjudicate jointly; the rest are
   re-validated and applied sequentially in deterministic actor order, so a
   depleted resource or taken item rejects later contenders naturally
4. apply deltas, append events

The engine knows nothing about time policy, perception, goals, or messages —
those live in the runtime. ``time`` is carried through for the event log only.
"""
from __future__ import annotations

from collections import defaultdict
from typing import Any, Iterable

from .actions import Action, ActionSchema, Outcome
from .ctx import Ctx, MechanicsError
from .delta import EMPTY_DELTA
from .events import ACCEPTED, Event, REJECTED, SYSTEM
from .rng import derive_rng
from .world import World


class Engine:
    def __init__(self, world: World, schemas: dict[str, ActionSchema], *, seed: int = 0):
        self.world = world
        self.schemas = dict(schemas)
        self.seed = seed
        self.events: list[Event] = []
        self._seq = 0

    # ------------------------------------------------------------------ api
    def ctx_for(self, action: Action, time: int) -> Ctx:
        rng = derive_rng(self.seed, "act", time, action.actor, action.name)
        return Ctx(self.world, action.actor, dict(action.args), time, rng)

    def step(self, actions: list[Action], *, time: int = 0) -> list[Event]:
        emitted: list[Event] = []

        proposals: list[tuple[Action, ActionSchema, Ctx, set[tuple]]] = []
        seen_actors: set[str] = set()
        for action in actions:
            if action.actor in seen_actors:
                emitted.append(self._emit(time, action, REJECTED, "duplicate_actor"))
                continue
            seen_actors.add(action.actor)
            schema = self.schemas.get(action.name)
            if schema is None:
                emitted.append(self._emit(time, action, REJECTED, "unknown_action"))
                continue
            if action.actor not in self.world.entities:
                emitted.append(self._emit(time, action, REJECTED, "unknown_actor"))
                continue
            ctx = self.ctx_for(action, time)
            check = schema.validate_args(ctx)
            if not check.ok:
                emitted.append(self._emit(time, action, REJECTED, check.reason))
                continue
            # validate_args normalized the bindings (e.g. "2" -> 2); make the
            # logged action carry the canonical form too
            action.args.update(ctx.args)
            try:
                loci = schema.write_loci(ctx)
            except (MechanicsError, KeyError, ValueError) as exc:
                emitted.append(self._emit(time, action, REJECTED, str(exc)))
                continue
            except Exception as exc:
                emitted.append(self._emit(time, action, REJECTED, _effect_error(exc)))
                continue
            if not loci:
                loci = {("noloci", action.actor, len(proposals))}
            proposals.append((action, schema, ctx, loci))

        for group in _contention_groups(proposals):
            emitted.extend(self._resolve_group(group, time))

        return emitted

    def apply_system(
        self,
        actor: str,
        label: str,
        delta,
        *,
        time: int,
        reason: str = "",
        args: dict[str, Any] | None = None,
        status: str = SYSTEM,
    ) -> Event:
        """Apply a delta outside adjudication (processes, plan steps,
        deliveries) and log it."""
        if not delta.is_empty():
            self.world.apply(delta)
        event = Event(self._next_seq(), time, actor, label, status, reason, dict(args or {}), delta)
        self.events.append(event)
        return event

    def log(self, actor: str, label: str, status: str, *, time: int, reason: str = "", args: dict | None = None) -> Event:
        return self.apply_system(actor, label, EMPTY_DELTA, time=time, reason=reason, args=args, status=status)

    # ------------------------------------------------------------ internals
    def _resolve_group(self, group: list, time: int) -> list[Event]:
        emitted: list[Event] = []
        by_resolver: dict[int, tuple[Any, list]] = {}
        sequential: list = []
        for proposal in sorted(group, key=lambda p: p[0].actor):
            resolver = proposal[1].resolver
            if resolver is None:
                sequential.append(proposal)
            else:
                by_resolver.setdefault(id(resolver), (resolver, []))[1].append(proposal)

        for resolver, partition in sorted(
            by_resolver.values(), key=lambda item: (type(item[0]).__qualname__, item[1][0][0].actor)
        ):
            key = "+".join(p[0].actor for p in partition)
            rng = derive_rng(self.seed, "group", time, key)
            try:
                outcomes = resolver.resolve_group(
                    [(action, schema, ctx) for action, schema, ctx, _loci in partition],
                    self.world,
                    rng,
                )
            except (MechanicsError, KeyError, ValueError) as exc:
                for action, _schema, _ctx, _loci in partition:
                    emitted.append(self._emit(time, action, REJECTED, str(exc)))
                continue
            except Exception as exc:
                for action, _schema, _ctx, _loci in partition:
                    emitted.append(self._emit(time, action, REJECTED, _effect_error(exc)))
                continue
            for outcome in outcomes:
                try:
                    if outcome.accepted and not outcome.delta.is_empty():
                        self.world.apply(outcome.delta)
                except (MechanicsError, KeyError, ValueError) as exc:
                    emitted.append(self._emit(time, outcome.action, REJECTED, str(exc)))
                    continue
                except Exception as exc:
                    emitted.append(self._emit(time, outcome.action, REJECTED, _effect_error(exc)))
                    continue
                emitted.append(
                    self._emit(
                        time,
                        outcome.action,
                        ACCEPTED if outcome.accepted else REJECTED,
                        outcome.reason,
                        outcome.delta,
                    )
                )

        for action, schema, ctx, _loci in sequential:
            try:
                check = schema.check(ctx)
                if not check.ok:
                    emitted.append(self._emit(time, action, REJECTED, check.reason))
                    continue
                delta = schema.resolve(ctx)
                if not delta.is_empty():
                    self.world.apply(delta)
            except (MechanicsError, KeyError, ValueError) as exc:
                emitted.append(self._emit(time, action, REJECTED, str(exc)))
                continue
            except Exception as exc:
                # World.apply restored the world; contain the surprise (e.g.
                # Inc on a string field -> TypeError) as a rejection instead
                # of killing the run
                emitted.append(self._emit(time, action, REJECTED, _effect_error(exc)))
                continue
            emitted.append(self._emit(time, action, ACCEPTED, "", delta))
        return emitted

    def _emit(self, time: int, action: Action, status: str, reason: str = "", delta=EMPTY_DELTA) -> Event:
        event = Event(
            self._next_seq(), time, action.actor, action.name, status, reason, dict(action.args), delta
        )
        self.events.append(event)
        return event

    def _next_seq(self) -> int:
        seq = self._seq
        self._seq += 1
        return seq


def _effect_error(exc: Exception) -> str:
    """Rejection reason for an exception the mechanics didn't anticipate."""
    return f"effect_error:{type(exc).__name__}"


def _contention_groups(proposals: list) -> Iterable[list]:
    parent = list(range(len(proposals)))

    def find(index: int) -> int:
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    def union(a: int, b: int) -> None:
        left, right = find(a), find(b)
        if left != right:
            parent[max(left, right)] = min(left, right)

    owner: dict[tuple, int] = {}
    # a trailing "*" locus subsumes every locus sharing its prefix — an Fx
    # without declared loci really does lock its actor's state. Exact
    # "*"=="*" matches still collide via `owner`, so packs using "*" as a
    # shared lock token keep working.
    wild_owner: dict[tuple, int] = {}
    prefix_members: dict[tuple, list[int]] = defaultdict(list)
    for index, (_action, _schema, _ctx, loci) in enumerate(proposals):
        for locus in loci:
            if locus in owner:
                union(index, owner[locus])
            else:
                owner[locus] = index
            prefix = locus[:-1]
            if locus and locus[-1] == "*":
                if prefix in wild_owner:
                    union(index, wild_owner[prefix])
                else:
                    wild_owner[prefix] = index
                    for member in prefix_members[prefix]:
                        union(index, member)
            elif prefix in wild_owner:
                union(index, wild_owner[prefix])
            prefix_members[prefix].append(index)

    groups: dict[int, list] = defaultdict(list)
    for index, proposal in enumerate(proposals):
        groups[find(index)].append(proposal)
    return [groups[key] for key in sorted(groups)]
