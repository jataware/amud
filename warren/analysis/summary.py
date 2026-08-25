"""Fold any warren-trace/1 into one structured, human-renderable summary.

Everything here derives from the trace format alone — no scenario knowledge —
so it applies identically to bridge_repair, a 100-agent evacuation, or
whatever comes next.
"""
from __future__ import annotations

import json
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable


@dataclass
class RunSummary:
    run: dict[str, Any] = field(default_factory=dict)
    goals: list[dict[str, Any]] = field(default_factory=list)
    population: dict[str, Any] = field(default_factory=dict)
    actions: dict[str, dict[str, Any]] = field(default_factory=dict)
    rejections: dict[str, int] = field(default_factory=dict)
    comms: dict[str, Any] = field(default_factory=dict)
    agents: dict[str, dict[str, Any]] = field(default_factory=dict)
    remote: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "run": self.run, "goals": self.goals, "population": self.population,
            "actions": self.actions, "rejections": self.rejections,
            "comms": self.comms, "agents": self.agents, "remote": self.remote,
        }

    def to_markdown(self) -> str:
        r = self.run
        lines = [
            f"# {r.get('scenario', 'run')} — {r.get('status', '?')} "
            f"(score {r.get('score', '?')})",
            "",
            f"seed {r.get('seed')} · sim {r.get('sim_seconds', '?')}s · "
            f"{r.get('events', 0)} events · {r.get('wakes', 0)} wakes · "
            f"engine {r.get('engine_version', '?')} · obs v{r.get('obs_version', '?')}",
            "",
            "## Goals",
            "| goal | status | done at | scope |",
            "|---|---|---|---|",
        ]
        for goal in self.goals:
            done = (f"t={goal['completed_at'] / 1000:.1f}s"
                    if goal.get("completed_at") is not None else "—")
            scope = ("hidden" if goal.get("public") is False
                     else (f"audience: {', '.join(goal['audience'])}"
                           if goal.get("audience") else "everyone"))
            if goal.get("scored") is False:
                scope += " · unscored"
            lines.append(f"| {goal['description'] or goal['id']} | "
                         f"{goal['status']} | {done} | {scope} |")

        p = self.population
        lines += ["", "## Population",
                  f"{p.get('agents', 0)} agents + {p.get('npcs', 0)} NPCs; "
                  f"{p.get('gone', 0)} left the world"
                  + (f" (first at t={p['first_gone_at'] / 1000:.1f}s)"
                     if p.get("first_gone_at") is not None else "")]

        lines += ["", "## Actions",
                  "| action | ok | rejected | aborted | mean duration |",
                  "|---|---|---|---|---|"]
        for name, row in sorted(self.actions.items(),
                                key=lambda kv: -kv[1]["accepted"]):
            mean = (f"{row['mean_duration_ms'] / 1000:.1f}s"
                    if row.get("mean_duration_ms") else "instant")
            lines.append(f"| {name} | {row['accepted']} | {row['rejected']} | "
                         f"{row['aborted']} | {mean} |")

        if self.rejections:
            lines += ["", "## Rejection reasons"]
            for reason, count in sorted(self.rejections.items(), key=lambda kv: -kv[1])[:10]:
                lines.append(f"- {reason} ×{count}")

        c = self.comms
        if c.get("messages_delivered"):
            lines += ["", "## Communication",
                      f"{c['messages_sent']} sent / {c['messages_delivered']} delivered"
                      + (" · by verb: " + ", ".join(
                          f"{k}×{v}" for k, v in sorted(c.get("by_action", {}).items()))
                         if c.get("by_action") else "")]

        lines += ["", "## Agents (top 12 by wakes)",
                  "| agent | wakes | acts | waits | rejected | gone at |",
                  "|---|---|---|---|---|---|"]
        top = sorted(self.agents.items(), key=lambda kv: -kv[1]["wakes"])[:12]
        for agent_id, row in top:
            gone = (f"t={row['gone_at'] / 1000:.1f}s"
                    if row.get("gone_at") is not None else "—")
            lines.append(f"| {agent_id} | {row['wakes']} | {row['acts']} | "
                         f"{row['waits']} | {row['rejected']} | {gone} |")
        if len(self.agents) > 12:
            lines.append(f"| … +{len(self.agents) - 12} more | | | | | |")

        if self.remote.get("remote_wakes"):
            lines += ["", "## Remote control",
                      f"{self.remote['remote_wakes']} audited remote wakes across "
                      f"{len(self.remote.get('agents', []))} agent(s); "
                      f"{self.remote.get('runner_errors', 0)} runner errors/timeouts"]
        return "\n".join(lines)


def summarize(records: Iterable[dict[str, Any]]) -> RunSummary:
    summary = RunSummary()
    header: dict[str, Any] = {}
    end: dict[str, Any] = {}
    goal_first_status: dict[str, dict[str, Any]] = {}
    goal_completed_at: dict[str, int] = {}
    action_stats: dict[str, Counter] = defaultdict(Counter)
    durations: dict[str, list[int]] = defaultdict(list)
    started_at: dict[tuple[str, str], int] = {}
    rejections: Counter = Counter()
    deliver_by_sender: Counter = Counter()
    comm_actions: Counter = Counter()
    agents: dict[str, Counter] = defaultdict(Counter)
    gone_at: dict[str, int] = {}
    remote_wakes = 0
    remote_agents: set[str] = set()
    max_t = 0
    n_events = n_wakes = 0

    for record in records:
        kind = record.get("kind")
        if kind == "header":
            header = record
        elif kind == "genesis":
            pass
        elif kind == "goals":
            for goal in record.get("goals", []):
                goal_first_status.setdefault(goal["id"], goal)
                goal_first_status[goal["id"]] = goal
                if (goal["status"] == "completed"
                        and goal["id"] not in goal_completed_at):
                    goal_completed_at[goal["id"]] = record.get("t", 0)
        elif kind == "event":
            n_events += 1
            max_t = max(max_t, record.get("t", 0))
            action, status = record.get("action", "?"), record.get("status", "?")
            actor = record.get("actor", "?")
            if action == "__deliver__":
                deliver_by_sender[actor] += 1
                continue
            if status == "system":
                continue
            action_stats[action][status] += 1
            if status == "progress" and record.get("reason") == "started":
                started_at[(actor, action)] = record.get("t", 0)
            if status in ("accepted", "aborted"):
                begun = started_at.pop((actor, action), None)
                if begun is not None and status == "accepted":
                    durations[action].append(record.get("t", 0) - begun)
            if status == "rejected":
                rejections[record.get("reason", "?")] += 1
                agents[actor]["rejected"] += 1
            for despawned in (record.get("delta") or {}).get("despawn", []):
                gone_at.setdefault(despawned, record.get("t", 0))
        elif kind == "wake":
            n_wakes += 1
            max_t = max(max_t, record.get("t", 0))
            agent = record.get("agent", "?")
            agents[agent]["wakes"] += 1
            decision = record.get("decision") or {}
            if decision.get("kind") == "act":
                agents[agent]["acts"] += 1
                if decision.get("name") in ("say", "radio", "call"):
                    comm_actions[decision["name"]] += 1
            else:
                agents[agent]["waits"] += 1
            if record.get("remote"):
                remote_wakes += 1
                remote_agents.add(agent)
        elif kind == "end":
            end = record
            max_t = max(max_t, record.get("t", 0))

    telemetry = end.get("telemetry", {})
    roster = list(header.get("agents", []))
    npcs = list(header.get("npcs", []))
    summary.run = {
        "scenario": header.get("scenario"), "seed": header.get("seed"),
        "engine_version": header.get("engine_version"),
        "obs_version": header.get("obs_version"),
        "params": header.get("meta", {}),
        "status": end.get("status", "unknown"), "score": end.get("score"),
        "sim_seconds": round(max_t / 1000, 1),
        "events": n_events, "wakes": n_wakes,
    }
    summary.goals = [
        {**goal, "completed_at": goal_completed_at.get(goal["id"])}
        for goal in goal_first_status.values()
    ]
    roster_gone = {a: t for a, t in gone_at.items() if a in set(roster) | set(npcs)}
    summary.population = {
        "agents": len(roster), "npcs": len(npcs), "gone": len(roster_gone),
        "first_gone_at": min(roster_gone.values()) if roster_gone else None,
    }
    summary.actions = {
        name: {
            "accepted": stats.get("accepted", 0),
            "rejected": stats.get("rejected", 0),
            "aborted": stats.get("aborted", 0),
            "mean_duration_ms": (sum(durations[name]) // len(durations[name])
                                 if durations.get(name) else None),
        }
        for name, stats in action_stats.items()
    }
    summary.rejections = dict(rejections)
    summary.comms = {
        "messages_sent": telemetry.get("messages_sent", sum(deliver_by_sender.values())),
        "messages_delivered": telemetry.get("messages_delivered",
                                            sum(deliver_by_sender.values())),
        "by_action": dict(comm_actions),
        "top_senders": dict(deliver_by_sender.most_common(5)),
    }
    summary.agents = {
        agent: {"wakes": c.get("wakes", 0), "acts": c.get("acts", 0),
                "waits": c.get("waits", 0), "rejected": c.get("rejected", 0),
                "gone_at": gone_at.get(agent)}
        for agent, c in agents.items()
    }
    summary.remote = {
        "remote_wakes": remote_wakes,
        "agents": sorted(remote_agents),
        "runner_errors": telemetry.get("runner_errors", 0),
    }
    return summary


def summarize_file(path: str | Path) -> RunSummary:
    with open(path) as handle:
        return summarize(json.loads(line) for line in handle if line.strip())


def main() -> None:  # pragma: no cover
    import argparse

    parser = argparse.ArgumentParser(description="Summarize a warren trace.")
    parser.add_argument("trace")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    summary = summarize_file(args.trace)
    print(json.dumps(summary.to_dict(), indent=1) if args.json
          else summary.to_markdown())


if __name__ == "__main__":  # pragma: no cover
    main()
