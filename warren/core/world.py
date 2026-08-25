"""Canonical world model: a typed, indexed entity/relation graph.

Design rules:
- immutable configuration lives in typed ``components`` (plus ``name``,
  ``template``, ``tags``); the only mutable part of an entity is ``state``
- placement, containment, ownership, and topology are relations, never fields
- the world maintains indexes (by kind, by component, occupants-by-container)
  so perception and affordance enumeration never scan every entity
- mutation happens only through ``apply(delta)``

Well-known relation kinds the kernel indexes but does not interpret:
``at`` (placement), ``holds`` (inventory), ``route`` (topology).
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Iterable, Iterator
import copy

from .components import deserialize_components, serialize_components
from .delta import Delta, DeltaError


PLACE = "place"


@dataclass
class Entity:
    id: str
    kind: str
    template: str = ""
    name: str = ""
    desc: str = ""
    tags: frozenset[str] = frozenset()
    components: dict[str, Any] = field(default_factory=dict)
    state: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.name:
            self.name = self.id
        if not isinstance(self.tags, frozenset):
            self.tags = frozenset(self.tags)

    def component(self, name: str) -> Any | None:
        return self.components.get(name)

    def has(self, component: str) -> bool:
        return component in self.components

    def has_tag(self, tag: str) -> bool:
        return tag in self.tags

    def clone(self) -> "Entity":
        return Entity(
            self.id,
            self.kind,
            self.template,
            self.name,
            self.desc,
            self.tags,
            dict(self.components),  # component instances are frozen; share them
            copy.deepcopy(self.state),
        )


@dataclass
class Relation:
    src: str
    kind: str
    dst: str
    props: dict[str, Any] = field(default_factory=dict)
    state: dict[str, Any] = field(default_factory=dict)

    def clone(self) -> "Relation":
        return Relation(self.src, self.kind, self.dst, dict(self.props), copy.deepcopy(self.state))


class World:
    def __init__(self) -> None:
        self.entities: dict[str, Entity] = {}
        self._out: dict[str, dict[str, dict[str, Relation]]] = defaultdict(dict)
        self._in: dict[str, dict[str, dict[str, Relation]]] = defaultdict(dict)
        self._by_kind: dict[str, set[str]] = defaultdict(set)
        self._by_component: dict[str, set[str]] = defaultdict(set)
        # bumped whenever the route graph or a route's open state changes, so
        # reachability caches (warren.space.path) know when to rebuild
        self.topology_rev = 0

    # ------------------------------------------------------------------ build
    def add_entity(self, entity: Entity) -> None:
        if entity.id in self.entities:
            raise ValueError(f"duplicate entity id: {entity.id!r}")
        self.entities[entity.id] = entity
        self._by_kind[entity.kind].add(entity.id)
        for component_name in entity.components:
            self._by_component[component_name].add(entity.id)

    def add_relation(self, relation: Relation) -> None:
        if relation.src not in self.entities:
            raise KeyError(f"relation source does not exist: {relation.src!r}")
        if relation.dst not in self.entities:
            raise KeyError(f"relation target does not exist: {relation.dst!r}")
        self._out[relation.src].setdefault(relation.kind, {})[relation.dst] = relation
        self._in[relation.dst].setdefault(relation.kind, {})[relation.src] = relation
        if relation.kind == "route":
            self.topology_rev += 1

    def remove_relation(self, src: str, kind: str, dst: str) -> None:
        self._out.get(src, {}).get(kind, {}).pop(dst, None)
        self._in.get(dst, {}).get(kind, {}).pop(src, None)
        if kind == "route":
            self.topology_rev += 1

    def _remove_entity(self, entity_id: str) -> None:
        entity = self.entities.pop(entity_id, None)
        if entity is None:
            return
        self._by_kind[entity.kind].discard(entity_id)
        for component_name in entity.components:
            self._by_component[component_name].discard(entity_id)
        for relation in list(self.relations_from(entity_id)):
            self.remove_relation(relation.src, relation.kind, relation.dst)
        for relation in list(self.relations_to(entity_id)):
            self.remove_relation(relation.src, relation.kind, relation.dst)

    # ------------------------------------------------------------------ query
    def get(self, entity_id: str) -> Entity:
        entity = self.entities.get(entity_id)
        if entity is None:
            raise KeyError(f"no such entity: {entity_id!r}")
        return entity

    def maybe(self, entity_id: str) -> Entity | None:
        return self.entities.get(entity_id)

    def by_kind(self, kind: str) -> list[Entity]:
        return [self.entities[eid] for eid in sorted(self._by_kind.get(kind, ()))]

    def with_component(self, component: str) -> list[Entity]:
        return [self.entities[eid] for eid in sorted(self._by_component.get(component, ()))]

    def relation(self, src: str, kind: str, dst: str) -> Relation | None:
        return self._out.get(src, {}).get(kind, {}).get(dst)

    def relations_from(self, src: str, kind: str | None = None) -> list[Relation]:
        buckets = self._out.get(src, {})
        if kind is not None:
            return [buckets[kind][dst] for dst in sorted(buckets.get(kind, ()))]
        return [
            buckets[k][dst]
            for k in sorted(buckets)
            for dst in sorted(buckets[k])
        ]

    def relations_to(self, dst: str, kind: str | None = None) -> list[Relation]:
        buckets = self._in.get(dst, {})
        if kind is not None:
            return [buckets[kind][src] for src in sorted(buckets.get(kind, ()))]
        return [
            buckets[k][src]
            for k in sorted(buckets)
            for src in sorted(buckets[k])
        ]

    def relations(self) -> Iterator[Relation]:
        for src in sorted(self._out):
            for kind in sorted(self._out[src]):
                for dst in sorted(self._out[src][kind]):
                    yield self._out[src][kind][dst]

    # ---------------------------------------------------------- placement
    def container_of(self, entity_id: str) -> str | None:
        """Immediate container: holder if held, else the ``at`` target."""
        holder = self.holder_of(entity_id)
        if holder is not None:
            return holder
        at = self._out.get(entity_id, {}).get("at", {})
        if not at:
            return None
        # An entity has at most one placement; enforced by MoveTo effects.
        return next(iter(sorted(at)))

    def place_of(self, entity_id: str) -> str | None:
        """The place an entity is ultimately located at (follows holders and
        vehicles). Returns the entity's own id for places."""
        seen: set[str] = set()
        current: str | None = entity_id
        while current is not None and current not in seen:
            seen.add(current)
            entity = self.entities.get(current)
            if entity is None:
                return None
            if entity.kind == PLACE:
                return current
            current = self.container_of(current)
        return None

    def holder_of(self, entity_id: str) -> str | None:
        held_by = self._in.get(entity_id, {}).get("holds", {})
        if not held_by:
            return None
        return next(iter(sorted(held_by)))

    def held_by(self, holder_id: str, *, tag: str | None = None, component: str | None = None) -> list[Entity]:
        items = [self.entities[r.dst] for r in self.relations_from(holder_id, "holds")]
        if tag is not None:
            items = [item for item in items if item.has_tag(tag)]
        if component is not None:
            items = [item for item in items if item.has(component)]
        return items

    def occupants(self, container_id: str) -> list[Entity]:
        """Entities directly placed at a container (not held items)."""
        placed = self._in.get(container_id, {}).get("at", {})
        return [self.entities[src] for src in sorted(placed) if src in self.entities]

    def colocated(self, entity_id: str) -> list[Entity]:
        """Entities at the same place, excluding the entity itself and the
        place. Includes entities inside the same non-place container."""
        place = self.place_of(entity_id)
        if place is None:
            return []
        container = self.container_of(entity_id) or place
        out = [e for e in self.occupants(container) if e.id != entity_id]
        if container != place:
            return out
        return out

    def adjacent_places(self, place_id: str, *, only_open: bool = True) -> list[Relation]:
        routes = self.relations_from(place_id, "route")
        if only_open:
            routes = [r for r in routes if r.state.get("open", True)]
        return routes

    # ------------------------------------------------------------------ mutate
    def apply(self, delta: Delta) -> None:
        """Apply a delta atomically: on any failure the world is restored to
        its exact prior state. Preflight gives early, teaching errors; the
        touched-set snapshot guarantees all-or-nothing even for failures
        preflight cannot anticipate (e.g. a type error mid-increment)."""
        self._preflight(delta)
        snapshot = self._snapshot_for(delta)
        try:
            self._apply_inner(delta)
        except BaseException:
            self._restore(snapshot)
            raise

    def _apply_inner(self, delta: Delta) -> None:
        # despawn-then-respawn of a live id arrives as a despawn+spawn pair in
        # one delta: clear those ids before spawning. All other despawns stay
        # last so state writes on a to-be-despawned entity keep working.
        respawn = {e.id for e in delta.spawn if e.id in self.entities} & set(delta.despawn)
        for entity_id in delta.despawn:
            if entity_id in respawn:
                self._remove_entity(entity_id)
        # insert clones, never the delta's own objects: applied deltas live on
        # in the event log, and a later apply mutating a shared Entity/Relation
        # would retroactively rewrite the logged snapshot (replay divergence)
        for entity in delta.spawn:
            self.add_entity(entity.clone())
        for entity_id, key, value in delta.set_state:
            self.get(entity_id).state[key] = value
        for entity_id, key, amount in delta.inc_state:
            state = self.get(entity_id).state
            state[key] = state.get(key, 0) + amount
        for src, kind, dst, key, value in delta.set_relation_state:
            relation = self.relation(src, kind, dst)
            if relation is None:
                raise KeyError(f"no such relation: {src} -{kind}-> {dst}")
            relation.state[key] = value
            if kind == "route" and key == "open":
                self.topology_rev += 1
        for src, kind, dst in delta.del_rel:
            self.remove_relation(src, kind, dst)
        for relation in delta.add_rel:
            self.add_relation(relation.clone())
        for entity_id in delta.despawn:
            if entity_id not in respawn:
                self._remove_entity(entity_id)

    def _preflight(self, delta: Delta) -> None:
        """Validate every reference before touching anything: a delta either
        applies completely or the world is left byte-for-byte unchanged."""
        live = self.entities.keys()
        spawned = {entity.id for entity in delta.spawn}
        gone: set[str] = set()

        def exists(entity_id: str) -> bool:
            return entity_id not in gone and (entity_id in live or entity_id in spawned)

        seen_spawn: set[str] = set()
        respawn = spawned & set(delta.despawn)
        for entity in delta.spawn:
            # a live id is fine when the same delta also despawns it: the
            # despawn is applied first (reset-in-place)
            if entity.id in live and entity.id not in respawn:
                raise DeltaError(f"spawn:duplicate_id:{entity.id}")
            if entity.id in seen_spawn:
                raise DeltaError(f"spawn:duplicate_id_in_delta:{entity.id}")
            seen_spawn.add(entity.id)
        for entity_id, key, _value in delta.set_state:
            if not exists(entity_id):
                raise DeltaError(f"set:{key}:no_such_entity:{entity_id}")
        for entity_id, key, _amount in delta.inc_state:
            if not exists(entity_id):
                raise DeltaError(f"inc:{key}:no_such_entity:{entity_id}")
        for src, kind, dst, _key, _value in delta.set_relation_state:
            if self.relation(src, kind, dst) is None:
                raise DeltaError(f"rset:no_such_relation:{src}-{kind}->{dst}")
        for relation in delta.add_rel:
            for endpoint in (relation.src, relation.dst):
                if not exists(endpoint):
                    raise DeltaError(
                        f"rel:{relation.kind}:no_such_entity:{endpoint}")
        for entity_id in delta.despawn:
            if not exists(entity_id):
                raise DeltaError(f"despawn:no_such_entity:{entity_id}")
            gone.add(entity_id)
        # del_rel of an absent relation stays tolerant (remove_relation is a
        # no-op); despawn cascades relation removal on its own.

    def _snapshot_for(self, delta: Delta) -> tuple:
        """Clone exactly the entities and relations this delta can touch."""
        entity_ids = {entity.id for entity in delta.spawn} | set(delta.despawn)
        entity_ids |= {i for i, _k, _v in delta.set_state}
        entity_ids |= {i for i, _k, _v in delta.inc_state}
        triples = {(s, k, d) for s, k, d, _f, _v in delta.set_relation_state}
        triples |= set(delta.del_rel)
        triples |= {(r.src, r.kind, r.dst) for r in delta.add_rel}
        entities: dict[str, "Entity | None"] = {}
        for entity_id in entity_ids:
            existing = self.entities.get(entity_id)
            entities[entity_id] = existing.clone() if existing is not None else None
            if existing is not None:
                # restoring a removed entity must restore its relations too
                for rel in self.relations_from(entity_id):
                    triples.add((rel.src, rel.kind, rel.dst))
                for rel in self.relations_to(entity_id):
                    triples.add((rel.src, rel.kind, rel.dst))
        relations: dict[tuple, "Relation | None"] = {}
        for src, kind, dst in triples:
            rel = self.relation(src, kind, dst)
            relations[(src, kind, dst)] = rel.clone() if rel is not None else None
        return (entities, relations, self.topology_rev, list(self.entities))

    def _restore(self, snapshot: tuple) -> None:
        entities, relations, rev, order = snapshot
        for entity_id in entities:
            if entity_id in self.entities:
                self._remove_entity(entity_id)
        for entity_id, stored in entities.items():
            if stored is not None:
                self.add_entity(stored)
        for (src, kind, dst), stored in relations.items():
            self.remove_relation(src, kind, dst)
            if stored is not None and src in self.entities and dst in self.entities:
                self.add_relation(stored)
        # re-adding entities moved them to the end; restore iteration order
        # (genesis serialization and the viewer's layout depend on it)
        self.entities = {key: self.entities[key] for key in order if key in self.entities}
        self.topology_rev = rev

    def clone(self) -> "World":
        world = World()
        for entity in self.entities.values():
            world.add_entity(entity.clone())
        for relation in self.relations():
            world.add_relation(relation.clone())
        return world


# ------------------------------------------------------------- serialization
def serialize_entity(entity: Entity) -> dict[str, Any]:
    return {
        "id": entity.id,
        "kind": entity.kind,
        "template": entity.template,
        "name": entity.name,
        "desc": entity.desc,
        "tags": sorted(entity.tags),
        "components": serialize_components(entity.components),
        "state": dict(entity.state),
    }


def deserialize_entity(payload: dict[str, Any]) -> Entity:
    return Entity(
        payload["id"],
        payload["kind"],
        payload.get("template", ""),
        payload.get("name", ""),
        payload.get("desc", ""),
        frozenset(payload.get("tags", ())),
        deserialize_components(payload.get("components", {})),
        dict(payload.get("state", {})),
    )


def serialize_relation(relation: Relation) -> dict[str, Any]:
    return {
        "src": relation.src,
        "kind": relation.kind,
        "dst": relation.dst,
        "props": dict(relation.props),
        "state": dict(relation.state),
    }


def deserialize_relation(payload: dict[str, Any]) -> Relation:
    return Relation(
        payload["src"],
        payload["kind"],
        payload["dst"],
        dict(payload.get("props", {})),
        dict(payload.get("state", {})),
    )


def serialize_world(world: World) -> dict[str, Any]:
    return {
        "entities": [serialize_entity(e) for e in world.entities.values()],
        "relations": [serialize_relation(r) for r in world.relations()],
    }


def deserialize_world(payload: dict[str, Any]) -> World:
    world = World()
    for entity_payload in payload.get("entities", ()):
        world.add_entity(deserialize_entity(entity_payload))
    for relation_payload in payload.get("relations", ()):
        world.add_relation(deserialize_relation(relation_payload))
    return world
