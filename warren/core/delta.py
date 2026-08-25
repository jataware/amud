"""Structured world mutations.

Worlds are only ever mutated by applying a ``Delta``; every applied delta is
attached to an event in the log, which is what makes replay, tracing, and the
viewer possible.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # pragma: no cover
    from .world import Entity, Relation


class DeltaError(ValueError):
    """A delta referenced something that doesn't exist. Raised by
    ``World.apply`` *before* any mutation, so the world is never left
    half-changed; the engine turns it into a rejected event."""


@dataclass(frozen=True)
class Delta:
    set_state: tuple[tuple[str, str, Any], ...] = ()
    inc_state: tuple[tuple[str, str, float], ...] = ()
    set_relation_state: tuple[tuple[str, str, str, str, Any], ...] = ()
    add_rel: tuple["Relation", ...] = ()
    del_rel: tuple[tuple[str, str, str], ...] = ()
    spawn: tuple["Entity", ...] = ()
    despawn: tuple[str, ...] = ()

    def merge(self, other: "Delta") -> "Delta":
        if other.is_empty():
            return self
        if self.is_empty():
            return other
        return Delta(
            set_state=self.set_state + other.set_state,
            inc_state=self.inc_state + other.inc_state,
            set_relation_state=self.set_relation_state + other.set_relation_state,
            add_rel=self.add_rel + other.add_rel,
            del_rel=self.del_rel + other.del_rel,
            spawn=self.spawn + other.spawn,
            despawn=self.despawn + other.despawn,
        )

    def is_empty(self) -> bool:
        return not (
            self.set_state
            or self.inc_state
            or self.set_relation_state
            or self.add_rel
            or self.del_rel
            or self.spawn
            or self.despawn
        )

    def touched_entities(self) -> set[str]:
        """Entity ids whose visible condition this delta changes."""
        touched: set[str] = set()
        touched.update(entity_id for entity_id, _f, _v in self.set_state)
        touched.update(entity_id for entity_id, _f, _v in self.inc_state)
        for src, _k, dst, _f, _v in self.set_relation_state:
            touched.add(src)
            touched.add(dst)
        for relation in self.add_rel:
            touched.add(relation.src)
            touched.add(relation.dst)
        for src, _kind, dst in self.del_rel:
            touched.add(src)
            touched.add(dst)
        touched.update(entity.id for entity in self.spawn)
        touched.update(self.despawn)
        return touched


EMPTY_DELTA = Delta()


def merge_all(deltas: "list[Delta] | tuple[Delta, ...]") -> Delta:
    merged = EMPTY_DELTA
    for delta in deltas:
        merged = merged.merge(delta)
    return merged


def canonicalize(merged: Delta, original, scratch) -> Delta:
    """Net-effect form of a sequentially-evaluated multi-effect delta.

    ``merged`` bucketizes operations by type, but ``World.apply`` executes
    buckets in a fixed order — which can disagree with the authored effect
    sequence (add-then-delete a relation would leave it existing). Given the
    ``original`` world and the ``scratch`` world the effects were evaluated
    against, rewrite the delta so applying it to ``original`` reproduces
    exactly the touched portion of ``scratch``:

    - spawn/despawn of the same id cancels; spawns carry their final scratch
      state
    - a field written by both set and inc collapses to one set of the final
      value; inc-only writes stay increments (they must remain commutative
      across contention groups that don't declare the locus)
    - relation adds/deletes become a presence diff (re-adds emit del+add and
      carry final relation state)
    """
    spawn_ids = {entity.id for entity in merged.spawn}
    net_spawn = tuple(scratch.entities[entity.id] for entity in merged.spawn
                      if entity.id in scratch.entities)
    # an id despawned and respawned within the sequence keeps its despawn:
    # the net form is a despawn+spawn pair (World.apply clears it first)
    net_despawn = tuple(entity_id for entity_id in dict.fromkeys(merged.despawn)
                        if entity_id in original.entities
                        and (entity_id not in scratch.entities
                             or entity_id in spawn_ids))
    dead = {entity.id for entity in merged.spawn
            if entity.id not in scratch.entities} | set(net_despawn)

    set_fields = {(i, k) for i, k, _v in merged.set_state}
    inc_fields = {(i, k) for i, k, _v in merged.inc_state}
    mixed = set_fields & inc_fields
    net_set, net_inc = [], []
    seen_set: set[tuple[str, str]] = set()
    for entity_id, key, value in merged.set_state:
        if entity_id in dead or entity_id in spawn_ids:
            continue  # gone, or already carried by the spawned entity
        if (entity_id, key) in mixed or (entity_id, key) in seen_set:
            continue  # collapsed below / last-write handled below
        # keep only the final set for this field
        final = next(v for i, k, v in reversed(merged.set_state)
                     if (i, k) == (entity_id, key))
        net_set.append((entity_id, key, final))
        seen_set.add((entity_id, key))
    for entity_id, key in sorted(mixed):
        if entity_id in dead or entity_id in spawn_ids:
            continue
        net_set.append((entity_id, key, scratch.entities[entity_id].state.get(key)))
    inc_totals: dict[tuple[str, str], Any] = {}
    for entity_id, key, amount in merged.inc_state:
        if entity_id in dead or entity_id in spawn_ids or (entity_id, key) in mixed:
            continue
        inc_totals[(entity_id, key)] = inc_totals.get((entity_id, key), 0) + amount
    net_inc = [(i, k, v) for (i, k), v in inc_totals.items()]

    touched = list(dict.fromkeys(
        [(r.src, r.kind, r.dst) for r in merged.add_rel]
        + list(merged.del_rel)))
    deleted_triples = set(merged.del_rel)
    net_add, net_del = [], []
    for src, kind, dst in touched:
        in_orig = original.relation(src, kind, dst) is not None
        scratch_rel = scratch.relation(src, kind, dst)
        if scratch_rel is not None and not in_orig:
            net_add.append(scratch_rel)
        elif scratch_rel is None and in_orig:
            net_del.append((src, kind, dst))
        elif scratch_rel is not None and in_orig and (src, kind, dst) in deleted_triples:
            net_del.append((src, kind, dst))   # re-added: del then add
            net_add.append(scratch_rel)
        elif scratch_rel is not None and in_orig:
            net_add.append(scratch_rel)        # overwrite/update semantics
    re_added = {(r.src, r.kind, r.dst) for r in net_add}
    net_rset = tuple(entry for entry in merged.set_relation_state
                     if (entry[0], entry[1], entry[2]) not in re_added
                     and scratch.relation(entry[0], entry[1], entry[2]) is not None)

    return Delta(
        set_state=tuple(net_set),
        inc_state=tuple(net_inc),
        set_relation_state=net_rset,
        add_rel=tuple(net_add),
        del_rel=tuple(net_del),
        spawn=net_spawn,
        despawn=net_despawn,
    )
