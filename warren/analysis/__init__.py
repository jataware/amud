"""Scenario-agnostic run analysis.

We deliberately don't commit to fixed evaluation metrics yet — instead,
``summarize`` extracts everything a trace can say about any run into one
structured summary (with a markdown rendering), and metrics can crystallize
out of what the summaries show across scenarios and agent populations.

    from warren.analysis import summarize_file
    print(summarize_file("runs/bridge_repair.jsonl").to_markdown())

    python -m warren.analysis runs/bridge_repair.jsonl [--json]
"""
from .summary import RunSummary, summarize, summarize_file

__all__ = ["RunSummary", "summarize", "summarize_file"]
