"""The named "talk to the planet" run plan: floor, selection and the seam.

No run loop, no model and no live service: the plan floor is a documented
plan beside ``default_run_plan``, the host's decision provider wins over it,
and the arbora contract records the world-query seam it names.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from meristem.graph.executor import resolve_plan
from meristem.graph.planet_talk import (
    PLAN_INSTRUCTIONS,
    PLAN_NAME,
    PLAN_SPECIALIST,
    WORLD_QUERY_TOOLS,
    names_plan,
    planet_talk_run_plan,
)
from meristem.graph.state import RunPlan, RunPlanUnavailable, RunRequest
from meristem.host_ports import HostPorts

CONFIG = {"agent_model": "test-model"}


@pytest.mark.spec("MERISTEM-RUN-R019")
def test_plan_lists_the_world_family_and_the_hosts_tools() -> None:
    request = RunRequest(
        task="What is flying over Berlin right now?",
        # A host tool the plan keeps, and one the family already names: deduped.
        allowed_tools=("blender.render", "world.track"),
    )
    plan = planet_talk_run_plan(request, CONFIG)
    assert plan.tool_names[: len(WORLD_QUERY_TOOLS)] == WORLD_QUERY_TOOLS
    assert plan.tool_names.count("world.track") == 1
    assert "blender.render" in plan.tool_names
    assert plan.instructions == PLAN_INSTRUCTIONS
    assert plan.steps == ("What is flying over Berlin right now?",)
    assert plan.model == "test-model"


@pytest.mark.spec("MERISTEM-RUN-R019")
def test_plan_context_prefixes_the_task_and_the_specialist_wins() -> None:
    request = RunRequest(
        task="summarise the scene",
        context="voice scene",
        agent_name=PLAN_SPECIALIST,
    )
    config = {"agent_model": "m", "specialists": {PLAN_SPECIALIST: "Custom directive"}}
    plan = planet_talk_run_plan(request, config)
    assert plan.steps == ("voice scene\n\nsummarise the scene",)
    assert plan.instructions == "Custom directive"
    # Without a named specialist the built-in directive answers.
    plain = planet_talk_run_plan(
        RunRequest(task="x", model_id="named-model"), {"planet_instructions": "cfg"}
    )
    assert plain.instructions == "cfg"
    assert plain.model == "named-model"


@pytest.mark.spec("MERISTEM-RUN-R019")
def test_plan_names_no_model_fails_closed() -> None:
    with pytest.raises(RunPlanUnavailable):
        planet_talk_run_plan(RunRequest(task="x"), {})


@pytest.mark.spec("MERISTEM-RUN-R019")
def test_selection_is_by_name_only() -> None:
    assert names_plan(RunRequest(task="x", metadata={"run_plan": PLAN_NAME}))
    assert names_plan(RunRequest(task="x", agent_name=PLAN_SPECIALIST))
    assert not names_plan(RunRequest(task="x"))
    assert not names_plan(RunRequest(task="x", metadata={"run_plan": "other"}))


@pytest.mark.spec("MERISTEM-RUN-R019")
async def test_resolve_plan_selects_the_named_floor_and_the_host_wins() -> None:
    # No host provider: the named request gets the planet floor.
    named = await resolve_plan(
        RunRequest(task="x", metadata={"run_plan": PLAN_NAME}), CONFIG
    )
    assert named.tool_names[: len(WORLD_QUERY_TOOLS)] == WORLD_QUERY_TOOLS
    # No host provider and no name: the documented fallback plan.
    plain = await resolve_plan(RunRequest(task="x"), CONFIG)
    assert plain.tool_names == ()
    # A host provider is registered: the host's plan wins, named or not —
    # meristem decides nothing.
    host = HostPorts(
        decide=lambda request: RunPlan(model="host-model", steps=("host",))
    )
    hosted = await resolve_plan(
        RunRequest(task="x", metadata={"run_plan": PLAN_NAME}, ports=host), CONFIG
    )
    assert hosted.model == "host-model"
    assert hosted.tool_names == ()


@pytest.mark.spec("MERISTEM-RUN-R019.1")
def test_the_contract_records_the_world_seam() -> None:
    contract = (
        Path(__file__).resolve().parents[1]
        / "specs"
        / "run"
        / "contracts"
        / "arbora.md"
    ).read_text(encoding="utf-8")
    assert "ARBORA-WORLD-R001" in contract
    assert "MERISTEM-RUN-R019" in contract
    for operation in WORLD_QUERY_TOOLS:
        assert operation in contract
