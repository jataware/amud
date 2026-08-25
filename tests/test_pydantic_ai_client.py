"""The pydantic-ai adapter, offline: FunctionModel scripts exact decisions,
TestModel proves an arbitrary model survives the loop, and the full stack
(pydantic-ai Agent -> structured Decision -> protocol -> engine) completes a
mission with a server-side crew. Skipped without the pydantic-ai extra.
"""
import asyncio
import json

import pytest

pytest.importorskip("pydantic_ai")
pytest.importorskip("fastapi.testclient")
import httpx  # noqa: E402
from pydantic_ai.messages import ModelResponse, ToolCallPart  # noqa: E402
from pydantic_ai.models.function import AgentInfo, FunctionModel  # noqa: E402
from pydantic_ai.models.test import TestModel  # noqa: E402

from warren.client import WarrenClient  # noqa: E402
from warren.client.driver import drive_agents  # noqa: E402
from warren.client.pydantic_ai import pydantic_ai_policy, render_briefing  # noqa: E402
from warren.serve import create_app  # noqa: E402


def scripted_engineer_model():
    """A FunctionModel that plays the bridge engineer by reading the rendered
    envelope — proving the prompt carries everything a model needs. It leans
    on the honest-affordances contract: `repair` appears in the prompt only
    when it is actually takeable."""
    state = {"announced": False}

    def decide(messages, info: AgentInfo) -> ModelResponse:
        prompt = messages[-1].parts[-1].content
        output_tool = info.output_tools[0].name

        def answer(**decision):
            return ModelResponse(parts=[ToolCallPart(output_tool, json.dumps(decision))])

        lines = prompt.splitlines()
        here = lines[0]
        carry = next((l for l in lines if l.startswith("You carry:")), "")
        if "You are busy" in prompt:
            return answer(reason="mid-action")
        if '"take"' in prompt and '"toolbox-1"' in prompt and "toolbox-1" not in carry:
            return answer(action="take", args={"item": "toolbox-1"},
                          reason="grab the toolbox")
        if '"repair"' in prompt:
            return answer(action="repair",
                          args={"item": "toolbox-1", "target": "bridge-1"},
                          reason="fix the bridge")
        if "toolbox-1" in carry and "at Bridge Deck" not in here:
            return answer(action="move_to", args={"dest": "bridge_deck"},
                          reason="head to the bridge")
        if ("at Bridge Deck" in here and "toolbox-1" in carry
                and not state["announced"]):
            state["announced"] = True
            return answer(action="radio",
                          args={"body": "bridge repaired — road to the clinic is open"},
                          reason="tell the medic")
        return answer(reason="wait")

    return FunctionModel(decide)


def test_briefing_renders_for_prompting():
    async def main():
        app = create_app()
        transport = httpx.ASGITransport(app=app)
        async with WarrenClient("http://t", transport=transport) as client:
            run = await client.create_run("bridge_repair", seed=3,
                                          controlled_agents=["engineer-1"])
            agent = await run.claim("engineer-1")
            briefing = await agent.briefing()
        text = render_briefing(briefing)
        assert "Sam the engineer" in text
        assert "repair:" in text or "- repair" in text     # catalog present
        assert "exactly one Decision" in text

    asyncio.run(main())


def test_function_model_engineer_completes_the_mission():
    async def main():
        app = create_app()
        transport = httpx.ASGITransport(app=app)
        async with WarrenClient("http://t", transport=transport) as client:
            run = await client.create_run("bridge_repair", seed=3,
                                          controlled_agents=["engineer-1"],
                                          npc_policy="solution")
            policy = pydantic_ai_policy(scripted_engineer_model())
            status = await drive_agents(run, {"engineer-1": policy}, wait=3.0)
        assert status == "completed"

    asyncio.run(main())


def test_note_to_self_memory_is_scoped_per_run():
    """One policy object reused across runs must not inject run-1's
    note_to_self into run-2's prompts: memory is keyed by the briefing's
    run-scoped identity, not the bare agent_id."""
    from dataclasses import replace

    from warren.protocol import AgentBriefing, ObservationEnvelope

    prompts = []

    def decide(messages, info: AgentInfo) -> ModelResponse:
        prompts.append(messages[-1].parts[-1].content)
        return ModelResponse(parts=[ToolCallPart(
            info.output_tools[0].name,
            json.dumps({"reason": "wait", "note_to_self": "SECRET-FROM-RUN-1"}))])

    def briefing(run_id: str) -> AgentBriefing:
        return AgentBriefing(
            briefing_id=f"{run_id}/a", revision=1, content_hash="sha256:same",
            agent_id="a", role="r", name="n", scenario="s", premise="p",
            objectives=[], tool_catalog=[], conventions={})

    def envelope(run_id: str, seq: int) -> ObservationEnvelope:
        return ObservationEnvelope(
            run_id=run_id, agent_id="a", observation_id=f"a#{seq}", seq=seq,
            sim_time_ms=0, reason="start", deadline_unix=None,
            briefing_revision=1, observation={}, text="hello", affordances=[])

    async def main():
        policy = pydantic_ai_policy(FunctionModel(decide))
        run1, run2 = briefing("run-1"), briefing("run-2")
        await policy(run1, envelope("run-1", 0))
        await policy(run1, envelope("run-1", 1))    # same run: note carried
        assert "SECRET-FROM-RUN-1" in prompts[1]
        await policy(run2, envelope("run-2", 0))    # new run: clean slate
        assert "SECRET-FROM-RUN-1" not in prompts[2]
        # a changed briefing within the same run id also resets the note
        await policy(replace(run1, content_hash="sha256:other"),
                     envelope("run-1", 2))
        assert "SECRET-FROM-RUN-1" not in prompts[3]

    asyncio.run(main())


def test_test_model_survives_the_loop():
    """TestModel emits schema-valid but arbitrary Decisions; the driver's
    rejection fallback and the protocol must absorb whatever it does. The
    coordinator isn't needed for the mission, so the run still completes."""
    async def main():
        app = create_app()
        transport = httpx.ASGITransport(app=app)
        async with WarrenClient("http://t", transport=transport) as client:
            run = await client.create_run("bridge_repair", seed=3,
                                          controlled_agents=["coord-1"],
                                          npc_policy="solution")
            policy = pydantic_ai_policy(TestModel())
            status = await drive_agents(run, {"coord-1": policy}, wait=3.0)
        assert status == "completed"

    asyncio.run(main())
