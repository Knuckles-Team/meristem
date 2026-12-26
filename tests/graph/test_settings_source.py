"""A run has one source for its settings (MERISTEM-RUN-R038)."""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any

import pytest
from pydantic_ai.messages import ModelResponse, TextPart
from pydantic_ai.models.function import FunctionModel

from meristem.graph import RunPlan, RunRequest, iterate_run
from meristem.graph.harness_cycle import run_cycle_tick
from meristem.graph.state import DEFAULT_MIN_CANDIDATE_SLOTS, RunBudget
from meristem.host_ports import HostPorts


def _model(_messages: Any, _info: Any) -> ModelResponse:
    return ModelResponse(parts=[TextPart("done")])


def _plan(**budget: Any) -> RunPlan:
    return RunPlan(
        model=FunctionModel(_model), steps=("q",), budget=RunBudget(**budget)
    )


async def _tick(ports: HostPorts, root: Path, **budget: Any) -> str | None:
    outcome = await run_cycle_tick(
        RunRequest(task="q", run_id="t1", ports=ports),
        _plan(**budget),
        task_class="c",
        graph=object(),
        library_query=lambda _class: [],
        write_envelope=lambda _envelope: "ref",
        root=root,
    )
    return outcome.abstain_reason


@pytest.mark.spec("MERISTEM-RUN-R038")
async def test_a_missing_decision_takes_no_value_from_the_code(tmp_path: Path) -> None:
    decided = HostPorts(decide=lambda _request: _plan())
    enough = DEFAULT_MIN_CANDIDATE_SLOTS
    missing = await _tick(decided, tmp_path, candidate_slots=enough)
    assert missing == "engine_decision_unavailable"
    received = {"candidate_slots": enough, "candidate_slots_min": enough + 1}
    assert await _tick(decided, tmp_path, **received) == "budget_below_contrast"


@pytest.mark.spec("MERISTEM-RUN-R038")
async def test_a_run_alone_uses_its_configuration(tmp_path: Path) -> None:
    alone = HostPorts()
    enough = DEFAULT_MIN_CANDIDATE_SLOTS
    below = await _tick(alone, tmp_path, candidate_slots=enough - 1)
    assert below == "budget_below_contrast"
    admitted = await _tick(alone, tmp_path, candidate_slots=enough)
    assert admitted not in ("budget_below_contrast", "engine_decision_unavailable")


@pytest.mark.spec("MERISTEM-RUN-R038")
@pytest.mark.parametrize(
    ("ports", "source"),
    [
        (HostPorts(), "configuration"),
        (HostPorts(decide=lambda _request: _plan()), "decision"),
    ],
)
async def test_the_record_of_a_run_names_the_source(
    ports: HostPorts, source: str
) -> None:
    request = RunRequest(task="q", ports=ports)
    first = [event async for event in iterate_run(request, plan=_plan())]
    [started] = [one for one in first if one["type"] == "run_started"]
    assert started["settings"] == source


@pytest.mark.spec("MERISTEM-RUN-R038")
def test_a_constant_of_the_configuration_stands_in_one_place() -> None:
    package = Path(__file__).parents[2] / "meristem"
    places: dict[str, list[str]] = {}
    for path in package.rglob("*.py"):
        for node in ast.parse(path.read_text(encoding="utf-8")).body:
            targets = node.targets if isinstance(node, ast.Assign) else []
            for target in targets:
                name = getattr(target, "id", "")
                assert not name.startswith("FALLBACK_"), (path.name, name)
                if name.startswith("DEFAULT_"):
                    places.setdefault(name, []).append(path.name)
    assert places and all(len(files) == 1 for files in places.values())
