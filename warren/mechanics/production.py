"""Production chains: resource nodes, crafting, building, producers.

Recipes are plain data owned by the scenario; this pack turns them into verbs.
Producer fixtures convert inputs+fuel to outputs *automatically* on a sim-time
process tick — agents build and supply the factory, they don't press "smelt"
forty times. (A manual ``produce`` verb exists for scenarios that want it.)
"""
from __future__ import annotations

from dataclasses import dataclass, field as dc_field

from ..core.actions import ActionSchema, Duration
from ..core.components import component
from ..core.ctx import Check, Ctx, MechanicsError, OK
from ..core.delta import Delta, merge_all
from ..core.effects import Fx
from ..core.params import ChoiceParam, EntityParam
from ..core.world import Entity, Relation, World
from ..runtime.processes import Process
from .pack import Pack


@component("resource_node")
class ResourceNode:
    resource: str
    per_gather: int = 1


@component("producer")
class Producer:
    recipes: tuple[str, ...]
    auto: bool = True


@dataclass(frozen=True)
class CraftRecipe:
    name: str
    inputs: dict[str, int]
    outputs: dict[str, int]


@dataclass(frozen=True)
class BuildRecipe:
    name: str
    inputs: dict[str, int]
    template: str
    components: dict = dc_field(default_factory=dict)
    state: dict = dc_field(default_factory=dict)
    glyph_key: str = ""


@dataclass(frozen=True)
class ProduceRecipe:
    name: str
    fixture_templates: tuple[str, ...]
    inputs: dict[str, int]
    outputs: dict[str, int]
    fuel: dict[str, int] = dc_field(default_factory=dict)


def _has_all(entity: Entity, needs: dict[str, int]) -> Check:
    for resource, amount in needs.items():
        if int(entity.state.get(resource, 0)) < amount:
            return Check(False, f"missing:{resource}:need_{amount}")
    return OK


def _consume_produce(entity_id: str, consume: dict[str, int], produce: dict[str, int]) -> Delta:
    ops = [(entity_id, r, -n) for r, n in sorted(consume.items())]
    ops += [(entity_id, r, n) for r, n in sorted(produce.items())]
    return Delta(inc_state=tuple(ops))


def production_pack(
    *,
    craft: list[CraftRecipe] = (),
    build: list[BuildRecipe] = (),
    produce: list[ProduceRecipe] = (),
    gather_ms: Duration | int | None = None,
    craft_ms: Duration | int | None = None,
    build_ms: Duration | int | None = None,
    auto_produce_every_ms: int | None = 4_000,
) -> Pack:
    craft_by_name = {r.name: r for r in craft}
    build_by_name = {r.name: r for r in build}
    produce_by_name = {r.name: r for r in produce}

    actions: list[ActionSchema] = [_gather_action(gather_ms)]
    if craft_by_name:
        actions.append(_craft_action(craft_by_name, craft_ms))
    if build_by_name:
        actions.append(_build_action(build_by_name, build_ms))
    if produce_by_name:
        actions.append(_produce_action(produce_by_name))

    processes = []
    if produce_by_name and auto_produce_every_ms:
        processes.append(Process(
            "auto_produce",
            every_ms=auto_produce_every_ms,
            fn=_auto_produce_fn(produce_by_name),
        ))
    return Pack("production", actions=actions, processes=processes)


# ------------------------------------------------------------------- gather
def _gather_action(duration) -> ActionSchema:
    def do_gather(ctx: Ctx) -> Delta:
        node_entity = ctx.entity("$node")
        node: ResourceNode = node_entity.component("resource_node")
        available = int(node_entity.state.get(node.resource, 0))
        amount = min(node.per_gather, available)
        if amount <= 0:
            raise MechanicsError(f"depleted:{node.resource}")
        return Delta(inc_state=(
            (node_entity.id, node.resource, -amount),
            (ctx.actor, node.resource, amount),
        ))

    def loci(ctx: Ctx) -> set[tuple]:
        node_entity = ctx.entity("$node")
        resource = node_entity.component("resource_node").resource
        return {("state", node_entity.id, resource), ("state", ctx.actor, resource)}

    def has_stock(ctx: Ctx, entity: Entity) -> bool:
        node: ResourceNode | None = entity.component("resource_node")
        return node is not None and int(entity.state.get(node.resource, 0)) > 0

    return ActionSchema(
        name="gather",
        params={"node": EntityParam(comp="resource_node", scope="colocated",
                                    where=has_stock, doc="A resource deposit here.")},
        effects=[Fx(do_gather, at=loci)],
        duration=duration,
        describe="Gather from {node}.",
    )


# -------------------------------------------------------------------- craft
def _craft_action(recipes: dict[str, CraftRecipe], duration) -> ActionSchema:
    def craftable(ctx: Ctx) -> list[str]:
        actor = ctx.actor_entity
        return [name for name, r in sorted(recipes.items()) if _has_all(actor, r.inputs).ok]

    def check(ctx: Ctx) -> Check:
        recipe = recipes.get(str(ctx.value("$recipe")))
        if recipe is None:
            return Check(False, "unknown_recipe")
        return _has_all(ctx.actor_entity, recipe.inputs)

    def do_craft(ctx: Ctx) -> Delta:
        recipe = recipes[str(ctx.value("$recipe"))]
        return _consume_produce(ctx.actor, recipe.inputs, recipe.outputs)

    return ActionSchema(
        name="craft",
        params={"recipe": ChoiceParam(options=craftable, doc="A recipe you can afford.")},
        require=[check],
        effects=[Fx(do_craft, at=lambda ctx: {("state", ctx.actor, "*")})],
        duration=duration,
        describe="Craft {recipe} from what you carry.",
    )


# -------------------------------------------------------------------- build
def _build_action(recipes: dict[str, BuildRecipe], duration) -> ActionSchema:
    def buildable(ctx: Ctx) -> list[str]:
        actor = ctx.actor_entity
        return [name for name, r in sorted(recipes.items()) if _has_all(actor, r.inputs).ok]

    def check(ctx: Ctx) -> Check:
        recipe = recipes.get(str(ctx.value("$recipe")))
        if recipe is None:
            return Check(False, "unknown_recipe")
        return _has_all(ctx.actor_entity, recipe.inputs)

    def do_build(ctx: Ctx) -> Delta:
        from ..core.components import COMPONENT_REGISTRY

        recipe = recipes[str(ctx.value("$recipe"))]
        place = ctx.world.place_of(ctx.actor)
        if place is None:
            raise MechanicsError("nowhere_to_build")
        index = 1
        while f"{recipe.template}-{index}" in ctx.world.entities:
            index += 1
        fixture_id = f"{recipe.template}-{index}"
        components = dict(recipe.components)
        fixture = Entity(
            fixture_id, "fixture", template=recipe.template,
            name=f"{recipe.template} {index}",
            components=components, state=dict(recipe.state),
        )
        consume = _consume_produce(ctx.actor, recipe.inputs, {})
        return consume.merge(Delta(
            spawn=(fixture,),
            add_rel=(Relation(fixture_id, "at", place),),
        ))

    return ActionSchema(
        name="build",
        params={"recipe": ChoiceParam(options=buildable, doc="A structure you can afford.")},
        require=[check],
        effects=[Fx(do_build, at=lambda ctx: {("state", ctx.actor, "*"),
                                              ("build", ctx.world.place_of(ctx.actor))})],
        duration=duration,
        describe="Build a {recipe} here.",
    )


# ------------------------------------------------------------------ produce
def _producible(fixture: Entity, recipes: dict[str, ProduceRecipe]) -> list[str]:
    producer: Producer | None = fixture.component("producer")
    if producer is None:
        return []
    out = []
    for name in producer.recipes:
        recipe = recipes.get(name)
        if recipe is None or fixture.template not in recipe.fixture_templates:
            continue
        needs = {**recipe.inputs}
        for resource, amount in recipe.fuel.items():
            needs[resource] = needs.get(resource, 0) + amount
        if _has_all(fixture, needs).ok:
            out.append(name)
    return out


def _run_recipe(fixture: Entity, recipe: ProduceRecipe) -> Delta:
    consume = {**recipe.inputs}
    for resource, amount in recipe.fuel.items():
        consume[resource] = consume.get(resource, 0) + amount
    return _consume_produce(fixture.id, consume, recipe.outputs)


def _produce_action(recipes: dict[str, ProduceRecipe]) -> ActionSchema:
    def options(ctx: Ctx) -> list[str]:
        fixture_id = ctx.args.get("fixture")
        fixture = ctx.world.maybe(str(fixture_id)) if fixture_id else None
        if fixture is None:
            return sorted(recipes)
        return _producible(fixture, recipes)

    def check(ctx: Ctx) -> Check:
        fixture = ctx.entity("$fixture")
        name = str(ctx.value("$recipe"))
        if name not in recipes:
            return Check(False, "unknown_recipe")
        if name not in _producible(fixture, recipes):
            return Check(False, f"cannot_produce:{name}")
        return OK

    def do_produce(ctx: Ctx) -> Delta:
        return _run_recipe(ctx.entity("$fixture"), recipes[str(ctx.value("$recipe"))])

    return ActionSchema(
        name="produce",
        params={
            "fixture": EntityParam(comp="producer", scope="colocated", doc="A machine here."),
            "recipe": ChoiceParam(options=options),
        },
        require=[check],
        effects=[Fx(do_produce, at=lambda ctx: {("state", ctx.ref("$fixture"), "*")})],
        describe="Run {recipe} at {fixture}.",
    )


def _auto_produce_fn(recipes: dict[str, ProduceRecipe]):
    def tick(world: World, time: int, rng) -> list[Delta]:
        deltas = []
        for fixture in world.with_component("producer"):
            if not fixture.component("producer").auto:
                continue
            ready = _producible(fixture, recipes)
            if ready:
                deltas.append(_run_recipe(fixture, recipes[ready[0]]))
        return deltas

    return tick
