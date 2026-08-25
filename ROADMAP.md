# Roadmap

Where WARREN is headed next. The engine, the eight bundled scenarios, the
viewer, and the `warren-agent/0` remote protocol are working today (178
tests); the items below are the known gaps between "working" and
"production evaluation harness," roughly in priority order.

## Remote agents & serving

- **Durable run store.** The `/v1` control plane runs on an in-memory
  `RunStore`; runs do not survive a server restart. Next slice: SQLite/WAL
  behind the same interface, plus retention/cleanup/quotas for hosted runs.
- **Provider adapters.** The briefing's ToolCatalog is provider-neutral
  strict JSON schema; thin Anthropic/OpenAI-format converters belong in the
  client library, alongside typed enums for choice parameters.
- **Richer briefings.** `s.brief(...)` covers role text, objectives, tools,
  and conventions; mechanics catalogs (recipes, producer tables) and
  structured team semantics are next, with briefing snapshot tests per
  scenario.
- **Structured terminal errors** on the spectator WebSocket (today a closed
  socket is the only signal).

## Reproducible evaluation

- **Trace manifest completeness.** Headers record format, observation
  version, engine version, Python version, and seed. Still to add: scenario
  source hash, captured `build_scenario(**params)`, and runner/policy
  identity — enough to re-run any trace byte-for-byte from its header.
- **Scoring harness.** Mission score and telemetry exist per run; a
  cross-run comparison harness (seed sweeps, ablation tables) does not yet.

## Scheduling

- **Simulated thinking time.** Wake batches are built conservatively, and in
  busy worlds they shrink toward single agents — slow LLM runners then
  serialize across batches. Planned: model decision latency as a simulated
  duration the scheduler can look ahead through, so concurrent inference
  survives dense event traffic.

## Scale

The engine comfortably outruns LLM inference through ~1,000 agents
(event-driven scheduling, sub-millisecond wakes; see
`examples/bench_scale.py`). Known constant-factor work before the next
order of magnitude: cached sorted views in the world's relation indexes,
memoized minimaps, and — if scripted populations beyond ~10K become a
target — a native kernel or per-zone sharding along the existing zone
boundaries.

## Scenarios

- Parameterized scale for `forge` (zone count / role multiplier) so one
  scenario spans demo-size to swarm-size.
- More packs: markets/negotiation (bids, contracts, reputation) and
  evidence/provenance mechanics are the two most-wanted building blocks for
  new scenario families.
