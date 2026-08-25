"""Record demo traces for every scenario and export viewer HTML.

    python examples/record_demos.py [scenario ...]

Writes runs/<scenario>.jsonl and runs/<scenario>.html.
"""
from __future__ import annotations

from pathlib import Path
import importlib
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from warren.viz import TraceRecorder, export_html
import inspect

DEMOS = {
    "bridge_repair": {"seed": 3, "until_ms": 300_000},
    "train_evacuation": {"seed": 7, "until_ms": 300_000},
    "pokemon_lite": {"seed": 11, "until_ms": 300_000},
    "factorio_lite": {"seed": 4, "until_ms": 900_000},
    "overcooked_lite": {"seed": 2, "until_ms": 420_000},
    "saboteur_bridge": {"seed": 6, "until_ms": 300_000},
    "forge": {"seed": 3, "until_ms": 900_000, "wake_text": False},
    "city_evacuation": {"seed": 7, "until_ms": 600_000},
}


def record(name: str) -> None:
    module = importlib.import_module(f"scenarios.{name}")
    spec = DEMOS.get(name, {})
    scenario = module.build_scenario(seed=spec.get("seed", 0))
    runners = {}
    if hasattr(module, "solution_runners"):
        fn = module.solution_runners
        params = inspect.signature(fn).parameters
        wants_scenario = any(p.name == "scenario" or p.kind is p.POSITIONAL_ONLY
                             for p in params.values())
        runners = fn(scenario) if wants_scenario else fn()
    sim = scenario.simulation(seed=spec.get("seed", 0), runners=runners)
    recorder = TraceRecorder(sim, {"desc": scenario.desc, "npcs": scenario.npc_ids,
                                   **scenario.meta},
                             wake_text=spec.get("wake_text", True))
    status = sim.run(until_ms=spec.get("until_ms", 600_000))
    recorder.finish()

    out = ROOT / "runs"
    recorder.write_jsonl(out / f"{name}.jsonl")
    export_html(recorder.records, out / f"{name}.html")
    print(f"{name}: {status} · score {sim.mission_score():.2f} · "
          f"{len(recorder.records)} records · t={sim.time / 1000:.1f}s "
          f"-> runs/{name}.html")


if __name__ == "__main__":
    names = sys.argv[1:] or list(DEMOS)
    for name in names:
        record(name)
