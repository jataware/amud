"""Drive WARREN agents with any pydantic-ai model over the remote protocol.

    uv sync --extra serve --extra pydantic-ai
    export ANTHROPIC_API_KEY=...
    uv run python examples/pydantic_ai_agent.py bridge_repair --agents engineer-1
    uv run python examples/pydantic_ai_agent.py bridge_repair --agents engineer-1 \
        --url http://127.0.0.1:8000        # against a running server

Without --url the server runs embedded (in-process ASGI, no network) and the
finished run is exported to runs/<scenario>_remote.html. Everyone not listed
in --agents runs the scenario's bundled crew server-side.
"""
from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path

import httpx

from warren.client import WarrenClient
from warren.client.driver import drive_agents
from warren.client.pydantic_ai import pydantic_ai_policy

DEFAULT_MODEL = "anthropic:claude-opus-5"


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("scenario")
    parser.add_argument("--agents", nargs="+", required=True)
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--pace", type=float, default=None)
    parser.add_argument("--url", default=None,
                        help="control-plane URL; omit to run the server embedded")
    args = parser.parse_args()

    transport = None
    app = None
    if args.url is None:
        from warren.serve import create_app

        app = create_app()
        transport = httpx.ASGITransport(app=app)

    async with WarrenClient(args.url or "http://embedded", transport=transport) as client:
        run = await client.create_run(args.scenario, seed=args.seed, pace=args.pace,
                                      controlled_agents=args.agents,
                                      npc_policy="solution")
        print(f"run {run.run_id} · scenario {run.manifest.scenario} "
              f"· ruleset {run.manifest.ruleset_hash[:18]}")

        policy = pydantic_ai_policy(args.model)

        def log(agent_id):
            def on(envelope, decision):
                what = decision.action or (f"sleep {decision.sleep_ms}ms"
                                           if decision.sleep_ms else "wait")
                print(f"[{agent_id} t={envelope.sim_time_ms / 1000:.1f}s] "
                      f"{what} — {decision.reason}")
            return on

        from warren.client.driver import drive_agent

        handles = [await run.claim(agent_id) for agent_id in args.agents]
        await asyncio.gather(*(
            drive_agent(handle, policy, on_decision=log(handle.agent_id))
            for handle in handles))
        status = await run.status()
        print(f"run ended: {status}")

        if app is not None:
            async with httpx.AsyncClient(transport=transport,
                                         base_url="http://embedded") as http:
                records = (await http.get(f"/runs/{run.run_id}/trace")).json()["records"]
            from warren.viz.html import export_html

            out = Path("runs") / f"{args.scenario}_remote.html"
            export_html(records, out)
            print(f"viewer -> {out}")


if __name__ == "__main__":
    asyncio.run(main())
