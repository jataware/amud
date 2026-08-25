"""Record a watchable 1,000-agent trace: the scale-benchmark world, skinned.

Same world, policies, and engine as ``bench_scale.py`` — this is not a
special demo build, it is the benchmark run with the recorder attached and
the forge skin on. Wake observation text is dropped (it is ~90% of trace
bytes at this population and the inspector's decision fields survive
without it).

    python examples/record_swarm_demo.py            # 1000 agents, 90 sim-s
    python examples/record_swarm_demo.py 500 120    # custom size / duration
"""
from __future__ import annotations

from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "examples"))

from bench_scale import build, runners_for
from warren.viz import TraceRecorder, export_html


def main(n_agents: int = 1000, sim_s: int = 90) -> None:
    scenario, n_zones = build(n_agents, demo=True)
    sim = scenario.simulation(seed=1, runners=runners_for(scenario, n_zones))
    recorder = TraceRecorder(
        sim, {"desc": scenario.desc, "npcs": scenario.npc_ids, **scenario.meta},
        wake_text=False)
    t0 = time.perf_counter()
    sim.run(until_ms=sim_s * 1000)
    recorder.finish()
    wall = time.perf_counter() - t0
    out = ROOT / "runs" / f"{scenario.name}.html"
    recorder.write_jsonl(ROOT / "runs" / f"{scenario.name}.jsonl")
    export_html(recorder.records, out)
    size_mb = out.stat().st_size / 1e6
    print(f"{scenario.name}: {n_agents} agents · {sim_s} sim-s in {wall:.1f}s wall "
          f"· {len(recorder.records)} records -> {out} ({size_mb:.1f} MB)")


if __name__ == "__main__":
    args = [int(v) for v in sys.argv[1:]]
    main(*args)
