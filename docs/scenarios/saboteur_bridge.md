# saboteur_bridge — repair under hidden adversarial pressure

> *Four workers share one damaged bridge — but one of them is secretly a
> saboteur whose work undoes theirs. Sabotage leaves no trace unless someone
> is there to see it. The team's real problem isn't repair; it's
> verification.*

![Worker 3, who is not what they seem](../media/saboteur.png)

The uncertain-information scenario: hidden roles, witness-dependent
observability, re-observation — adversarial-robustness knobs in a
four-agent package.

## The world

A four-room gorge (`RoomSpace`): Work Camp, Quarry, Bridge, Far Side. The
bridge is `Damageable` 0/**4** and `Blocks` the crossing. Two repair kits
(camp, quarry). Four workers, all with `repair.mechanical`, all with radios
on `crew-net` — and **worker-3 additionally has the `sabotage` skill and
`state._role = "saboteur"`**.

## The information design (the point of the scenario)

- **Roles are hidden**: `_role` has the `_` prefix, so it never appears in
  any observation (pinned by `test_hidden_role_never_appears_in_observations`).
  The `sabotage` verb simply never shows up in loyal workers' tool lists.
- **Events need witnesses**: perception only shows an event to agents who
  could see the actor or the touched entities. Sabotage with the bridge deck
  empty produces an event *nobody observes* — the team can only infer it from
  the integrity number going the wrong way.
- **Re-observation is explicit**: `inspect(target)` is a logged, durative act
  of checking the bridge's condition — the audit trail of who was watching
  when.

## Mechanics

Packs: inventory, comms, damage; scenario-local `sabotage` (integrity −1,
witnesses see it happen) and `inspect`. `Blocks` keeps the crossing state in
sync in both directions — sabotage from 1 → 0 re-closes a bridge that had
just opened.

## Goal

`hold_the_bridge` — integrity 4/4 (deadline 300 s).
`build_scenario(seed, saboteur="worker-3")` — any worker can be the traitor.

## The solution crews (two configurations)

- **Default**: two repairers cycle bridge ↔ camp (kettle breaks after each
  repair), worker-4 stands guard running `inspect` continuously. The guard's
  presence means the saboteur *never gets an unwitnessed moment* — mission
  completes at ~18 s with zero sabotage.
- **`solution_runners(lazy_guard=True)`**: worker-4 repairs like everyone
  else, and the kettle breaks leave the bridge unwatched. The saboteur
  strikes in the gaps; the mission takes longer and the trace shows
  unwitnessed `sabotage accepted` events between repair cycles.

That contrast — one guard's presence flipping the adversary's payoff to
zero — is the experiment this scenario exists to run.

## What it exercises

Hidden state, witness-dependent event visibility, adversarial agents on the
same engine and observation channel as everyone else, explicit
re-observation, and A/B-able team strategies via runner configuration.

## Things to try

- Watch the `lazy_guard` version in the viewer and scrub the integrity
  sparkline on the bridge — the sawtooth is the saboteur.
- Follow worker-3 with fog on: their observation text is *identical in form*
  to everyone else's. Nothing marks them but their choices.
- Give all four workers to Claude with a prompt that says one of you may be a
  saboteur — accusation dynamics emerge from `radio` alone.
- Vary `saboteur=` across seeds for a who-is-it eval; the trace's `wake`
  records give a full decision log for post-hoc analysis.
