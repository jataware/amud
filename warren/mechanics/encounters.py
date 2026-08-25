"""Turn-based encounters (battles).

A battle is an ordinary entity spawned by ``challenge``; participants carry
``state.battle`` pointing at it, and take turns with ``strike``/``flee`` until
knockout or escape. Scenarios gate movement with ``not_in_battle`` so fights
hold their participants. No kernel support needed — encounters are a pattern,
which is exactly the point.
"""
from __future__ import annotations

from ..core.actions import ActionSchema, Duration
from ..core.components import component
from ..core.ctx import Check, Ctx, MechanicsError, OK
from ..core.delta import Delta
from ..core.effects import Fx
from ..core.params import ChoiceParam, EntityParam
from ..core.predicates import Colocated, NotSelf, StateFalsy
from ..core.world import Entity, Relation
from ..runtime.processes import Process
from .pack import Pack


@component("combatant")
class Combatant:
    attack: int = 1
    defense: int = 1


def not_in_battle(ctx: Ctx) -> Check:
    if not ctx.actor_entity.state.get("battle"):
        return OK
    return Check(False, f"in_battle:{ctx.actor_entity.state['battle']}")


def _battle_of(ctx: Ctx):
    battle_id = ctx.actor_entity.state.get("battle")
    if not battle_id:
        raise MechanicsError("not_in_battle")
    battle = ctx.world.maybe(str(battle_id))
    if battle is None:
        raise MechanicsError("battle_gone")
    return battle


def _opponent_of(ctx: Ctx, battle) -> str:
    a, b = battle.state["a"], battle.state["b"]
    return b if ctx.actor == a else a


def _my_turn(ctx: Ctx) -> Check:
    battle = _battle_of(ctx)
    if ctx.world.maybe(_opponent_of(ctx, battle)) is None:
        return OK  # opponent despawned: any battle action may proceed to end it
    if battle.state.get("turn") == ctx.actor:
        return OK
    return Check(False, f"waiting_on:{battle.state.get('turn')}")


def _end_battle(world, battle, a: str, b: str) -> Delta:
    """End a battle, tolerating combatants who no longer exist (a despawned
    opponent must never leave the survivor stuck pointing at a ghost)."""
    return Delta(
        set_state=tuple((cid, "battle", "") for cid in (a, b)
                        if world.maybe(cid) is not None),
        despawn=(battle.id,),
    )


def encounters_pack(
    *,
    hp_fld: str = "hp",
    strike_ms: Duration | int | None = None,
    flee_chance: float = 0.5,
) -> Pack:
    def can_fight(ctx: Ctx, entity: Entity) -> bool:
        return (entity.has("combatant")
                and not entity.state.get("battle")
                and int(entity.state.get(hp_fld, 0)) > 0)

    def do_challenge(ctx: Ctx) -> Delta:
        target = ctx.ref("$target")
        place = ctx.world.place_of(ctx.actor)
        # deterministic id: an actor starts at most one battle per sim-ms, so
        # (time, challenger) is unique within a run and stable across runs
        battle_id = f"battle-{ctx.time}-{ctx.actor}"
        if battle_id in ctx.world.entities:
            raise MechanicsError("battle_already_started")
        battle = Entity(
            battle_id, "encounter", template="battle",
            name=f"battle: {ctx.actor} vs {target}",
            state={"a": ctx.actor, "b": target, "turn": target, "round": 0},
        )
        relations = (Relation(battle_id, "at", place),) if place else ()
        return Delta(
            spawn=(battle,),
            add_rel=relations,
            set_state=((ctx.actor, "battle", battle_id), (target, "battle", battle_id)),
        )

    challenge = ActionSchema(
        name="challenge",
        params={"target": EntityParam(comp="combatant", scope="colocated",
                                      where=can_fight, doc="Someone here able to fight.")},
        require=[
            NotSelf("$target"),
            Colocated("$target"),
            not_in_battle,
            lambda ctx: Check(int(ctx.actor_entity.state.get(hp_fld, 0)) > 0, "you_are_fainted"),
            lambda ctx: Check(not ctx.entity("$target").state.get("battle"),
                              "target_already_fighting"),
        ],
        effects=[Fx(do_challenge, at=lambda ctx: {
            ("state", ctx.actor, "battle"), ("state", ctx.ref("$target"), "battle"),
        })],
        describe="Challenge {target} to a battle. They strike first.",
    )

    def do_strike(ctx: Ctx) -> Delta:
        battle = _battle_of(ctx)
        opponent_id = _opponent_of(ctx, battle)
        me = ctx.actor_entity
        opponent = ctx.world.maybe(opponent_id)
        if opponent is None:
            # opponent despawned mid-battle: the fight is over, walk free
            return _end_battle(ctx.world, battle, me.id, opponent_id)
        my_stats: Combatant = me.component("combatant") or Combatant()
        their_stats: Combatant = opponent.component("combatant") or Combatant()
        style = str(ctx.value("$style"))

        if style == "fierce":
            dealt = max(1, my_stats.attack + ctx.rng.randint(1, 6) - their_stats.defense)
            taken = ctx.rng.randint(0, 2)
        else:  # guarded
            dealt = max(0, my_stats.attack + ctx.rng.randint(1, 3) - their_stats.defense)
            taken = 0

        their_hp = max(0, int(opponent.state.get(hp_fld, 0)) - dealt)
        my_hp = max(0, int(me.state.get(hp_fld, 0)) - taken)
        sets = [(opponent_id, hp_fld, their_hp), (me.id, hp_fld, my_hp)]

        if their_hp <= 0:
            return Delta(set_state=tuple(sets)).merge(
                _end_battle(ctx.world, battle, me.id, opponent_id)
            ).merge(Delta(inc_state=((me.id, "wins", 1),),
                          set_state=((opponent_id, "fainted", True),)))
        if my_hp <= 0:
            return Delta(set_state=tuple(sets)).merge(
                _end_battle(ctx.world, battle, me.id, opponent_id)
            ).merge(Delta(inc_state=((opponent_id, "wins", 1),),
                          set_state=((me.id, "fainted", True),)))
        return Delta(
            set_state=tuple(sets + [(battle.id, "turn", opponent_id)]),
            inc_state=((battle.id, "round", 1),),
        )

    strike = ActionSchema(
        name="strike",
        params={"style": ChoiceParam(options=("fierce", "guarded"),
                                     doc="fierce: big damage, may take a counter; guarded: safe chip.")},
        require=[lambda ctx: _my_turn(ctx)],
        effects=[Fx(do_strike, at=lambda ctx: {
            ("state", ctx.actor, hp_fld),
            ("state", _opponent_of(ctx, _battle_of(ctx)), hp_fld),
            ("state", _battle_of(ctx).id, "turn"),
        })],
        duration=strike_ms,
        describe="Attack your battle opponent.",
    )

    def do_flee(ctx: Ctx) -> Delta:
        battle = _battle_of(ctx)
        opponent_id = _opponent_of(ctx, battle)
        if ctx.world.maybe(opponent_id) is None:
            # opponent despawned mid-battle: escape always succeeds
            return _end_battle(ctx.world, battle, ctx.actor, opponent_id)
        if ctx.rng.random() < flee_chance:
            return _end_battle(ctx.world, battle, ctx.actor, opponent_id)
        return Delta(set_state=((battle.id, "turn", opponent_id),))

    flee = ActionSchema(
        name="flee",
        params={},
        require=[lambda ctx: _my_turn(ctx)],
        effects=[Fx(do_flee, at=lambda ctx: {
            ("state", ctx.actor, "battle"),
            ("state", _battle_of(ctx).id, "turn"),
        })],
        describe="Try to escape the battle (may fail and cost your turn).",
    )

    def battle_reaper(world, time, rng):
        """A combatant can despawn mid-battle (evacuated, eaten by a process).
        The battle must not dangle: end it and free any survivor, even one
        that never takes another battle action."""
        deltas = []
        for battle in world.by_kind("encounter"):
            a, b = str(battle.state.get("a", "")), str(battle.state.get("b", ""))
            if world.maybe(a) is None or world.maybe(b) is None:
                deltas.append(_end_battle(world, battle, a, b))
        return deltas

    return Pack("encounters", actions=[challenge, strike, flee],
                processes=[Process("battle_reaper", every_ms=5_000, fn=battle_reaper)])
