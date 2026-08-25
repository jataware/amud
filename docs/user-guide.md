# WARREN User Guide

How to run simulations, watch them, and host them — no engine knowledge
required. If you want to *build* scenarios or extend the engine, read the
[developer guide](developer-guide.md) and the [authoring guide](authoring.md).

## Install

```bash
cd warren
uv sync --extra dev          # engine + tests
uv sync --extra serve        # + FastAPI/uvicorn for live hosting
uv sync --extra llm          # + the Anthropic SDK for examples/llm_agents.py
```

Python 3.10+. The engine itself has **zero runtime dependencies**; `serve` and
the LLM example are optional extras.

## Run the demos

No install needed to just *watch*: hosted copies of every demo live at
[jataware.com/demos/amud](https://www.jataware.com/demos/amud/) — e.g.
[forge](https://www.jataware.com/demos/amud/forge.html) or the
[100-agent city evacuation](https://www.jataware.com/demos/amud/city_evacuation.html).

To record them yourself:

```bash
uv run python examples/record_demos.py
```

This runs every scenario with its known-good crew and writes, per scenario:

- `runs/<name>.jsonl` — the trace (replay file, scoring input, wire format)
- `runs/<name>.html` — a **self-contained viewer**: one file, double-click it,
  no server, no install. Send it to anyone.

Record a single scenario: `uv run python examples/record_demos.py pokemon_lite`.

## The viewer

![The evacuation, mid-run](media/train_evacuation.png)

| Control | Action |
|---|---|
| drag / wheel | pan / zoom (**god mode** — you see everything) |
| click an agent (map or roster) | inspect: state, inventory, its last *observation* and decision |
| **follow** (inspector or roster click) | lock the camera to that agent and apply *its* fog-of-war |
| `esc` | let go (back to god mode) |
| `space`, scrub bar, `← →` | play/pause, jump anywhere, nudge ±1 s |
| `[` `]` | step through the selected agent's wakes one by one |
| speed selector | 2× – 128× sim-time playback |

The panels:

- **Goals & world state** (top-left) — live goal status (🔒 = hidden from all
  agents; 🎭 = a secret brief only some agents receive — hover to see who),
  plus the army-at-a-glance line: how many agents are acting / sleeping /
  idle / gone right now and the most common current actions.
- **Events** (left) — the complete run with arguments, past and future,
  synced with the playhead (current row highlighted, future dimmed). Clicking
  a row jumps to that moment *and focuses the actor in the inspector*.
  ✉️ messages, ✕ rejections, ⚠ aborted plans, ⚙ world processes.
- **Time panel** (bottom) — playback controls plus one swimlane per agent,
  all on a single shared time axis: colored bars are durative actions (width
  = duration), gray bars are sleeps, diamonds are instant actions, ✕ ticks
  are rejections. Hovering a bar shows the action, its arguments, and its
  exact duration. Below the lanes sit an event-density histogram, a time
  ruler, and the scrub bar — all on the same axis. Click a lane's name to
  follow that agent; click anywhere to jump in time. The header carries a
  color legend for every action in the run.
- **Inspector** (right, on click) — a unit panel in three layers. The **NOW
  card** states the agent's current phase loudly: ⚡ acting (action, args,
  live progress bar, time left, and a link to the wake that *launched* it),
  💤 sleeping (until when), ○ idle, or 💀 gone. Below it, the **trajectory**:
  every wake the agent ever had as one scrollable timeline — the row
  governing the playhead auto-expands with the full *observation they
  actually read* and the decision they returned; every row (past and future)
  jumps the playhead when clicked, and `[` / `]` step through them. Evacuated
  or despawned agents stay inspectable. This is the fastest answer to "why
  did it do that?".
- **On the map**: every acting agent carries a progress bar (fill = how far
  through the action, color = which action); sleepers show 💤; the selected
  or followed agent leaves a fading movement trail with a dashed ghost of
  where they're headed. Watch for floating `+2 medkit` deltas, envelopes in
  flight, and goal toasts as the run plays.

![Follow mode: fog-of-war from one conductor's point of view](media/train_evacuation_follow.png)

### Skins

Scenarios that declare a **skin pack** (`forge`, `city_evacuation`,
`train_evacuation`, `overcooked_lite`) render with animated pixel art —
4-direction walk cycles, terrain tiles, multi-tile props — instead of the
emoji theme. This is purely presentational: the simulation, observations,
and traces are identical either way, and any entity the pack doesn't cover
falls back to emoji automatically. Packs are data-only directories under
[`scenarios/skins/`](../scenarios/skins); see the
[authoring guide](authoring.md#skin-packs-game-quality-art-per-scenario) to
make one.

## Host a live simulation

```bash
uv run uvicorn --factory warren.serve:app --port 8000
```

- `http://127.0.0.1:8000/` — pick a scenario, start a run
- `POST /runs?scenario=train_evacuation&seed=7&pace=4` — start programmatically
  (`pace=4` → simulation runs 4× wall-clock speed; `pace=1` is real time)
- `http://127.0.0.1:8000/runs/run-1/viewer` — the live spectator page

Any number of spectators can join mid-run: each gets the full history first,
then the live tail, over one WebSocket. Follow/god-mode is per-spectator.
`GET /runs` lists runs with status and spectator counts.

## Control agents remotely

Any agent can be driven from outside the process over the
[warren-agent/0 protocol](protocol.md) — claim, briefing, long-poll
observations, idempotent commands:

```python
from warren.client import WarrenClient

async with WarrenClient("http://127.0.0.1:8000") as client:
    run = await client.create_run("bridge_repair",
                                  controlled_agents=["engineer-1"])
    agent = await run.claim("engineer-1")
    briefing = await agent.briefing()
    async for envelope in agent.observations():
        await agent.act(envelope.observation_id, "move_to",
                        {"dest": "bridge_deck"})
```

Everyone not remotely controlled runs the scenario's bundled crew
(`npc_policy="solution"`) or idles (`"none"`). Spectate the same run live at
`/runs/<id>/viewer`; the trace records the briefing revision plus the
observation and command id behind every remote decision.

## Drive agents with pydantic-ai (or any framework)

The generic integration point is one async function
(`(briefing, envelope) -> decision`); `warren.client.driver.drive_agents`
handles claiming, long-polling, idempotent command ids, and fallbacks. The
bundled adapter turns any pydantic-ai model into such a policy:

```bash
uv sync --extra serve --extra pydantic-ai
export ANTHROPIC_API_KEY=...
uv run python examples/pydantic_ai_agent.py bridge_repair --agents engineer-1
```

```python
from warren.client.driver import drive_agents
from warren.client.pydantic_ai import pydantic_ai_policy

policy = pydantic_ai_policy("anthropic:claude-opus-5")
status = await drive_agents(run, {"engineer-1": policy})
```

The briefing becomes stable instructions (cache-friendly), each observation
becomes one user turn, and the model answers with a structured Decision.
pydantic-ai's `TestModel`/`FunctionModel` make the whole loop testable
offline — the test suite completes the bridge mission with a scripted
FunctionModel reading only the rendered prompt.

## Summarize any run

```bash
uv run python -m warren.analysis runs/city_evacuation.jsonl
```

One scenario-agnostic summary per trace — outcome, goal timeline, action and
rejection histograms, comms volume, per-agent activity, remote audit stats —
as markdown (or `--json`). This is deliberately *not* a fixed metric suite:
metrics can crystallize out of what summaries show across runs.

## Drive agents with Claude

```bash
uv sync --extra llm
export ANTHROPIC_API_KEY=...      # or `ant auth login`
uv run python examples/llm_agents.py bridge_repair --pace 4
uv run python examples/llm_agents.py pokemon_lite --agents ash --seed 2
```

Named agents get an LLM runner (one conversation each, decisions as JSON);
unnamed ones keep their scripted crew. LLM calls within a wake batch run
concurrently. The run is recorded to `runs/<scenario>_llm.html` when it ends.

## Reading a trace yourself

Traces are line-delimited JSON. Useful one-liners:

```bash
# what happened, in order
jq -r 'select(.kind=="event") | "\(.t)\t\(.actor)\t\(.action)\t\(.status)\t\(.reason)"' runs/bridge_repair.jsonl

# every decision one agent made
jq -r 'select(.kind=="wake" and .agent=="medic-1") | "\(.t)\t\(.decision)"' runs/bridge_repair.jsonl

# final score and diagnostics
jq 'select(.kind=="end")' runs/bridge_repair.jsonl
```

## Regenerating docs media

```bash
uv pip install playwright pillow
uv run python examples/record_demos.py && uv run python examples/capture_media.py
```

## The scenarios

| Scenario | One-liner | Doc |
|---|---|---|
| `bridge_repair` | Repair the bridge, radio the team, resupply the clinic | [docs](scenarios/bridge_repair.md) |
| `train_evacuation` | 40 people, 4 platforms, capacity-limited trains | [docs](scenarios/train_evacuation.md) |
| `pokemon_lite` | Cross the wild route, beat the gym leader | [docs](scenarios/pokemon_lite.md) |
| `factorio_lite` | Bootstrap a circuit factory from raw rock | [docs](scenarios/factorio_lite.md) |
| `overcooked_lite` | Two cooks, one tiny kitchen, order pressure | [docs](scenarios/overcooked_lite.md) |
| `saboteur_bridge` | One of the repair crew doesn't want it fixed | [docs](scenarios/saboteur_bridge.md) |
| `city_evacuation` | 100 agents, random trains, rumors, and rubble | [docs](scenarios/city_evacuation.md) |
| `forge` | A six-zone war economy: mine, haul, smelt, ship — under raider pressure | [docs](scenarios/forge.md) |
