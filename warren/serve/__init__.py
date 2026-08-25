"""WARREN serve: host live simulations for spectators.

    uv run uvicorn warren.serve:app --factory     # or: python -m warren.serve

Endpoints:
    GET  /                          scenario picker
    POST /runs                      {"scenario": name, "seed": 0, "pace": 4.0}
    GET  /runs                      list runs
    GET  /runs/{run_id}/viewer      live PixiJS spectator page
    WS   /runs/{run_id}/ws          trace-record stream (history + live tail)
"""
from .app import create_app

app = create_app

__all__ = ["create_app", "app"]
