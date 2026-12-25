"""The time limit of a run counts work, and no waiting for a place or for a person."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from typing import Any

import pytest
from pydantic_ai import Agent, FunctionToolset
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import FunctionModel

from meristem.graph.budget import LiveSharedBudget
from meristem.graph.executor import iterate_run
from meristem.graph.run_clock import PlacedModel, RunClock
from meristem.graph.state import (
    DependencyPlan,
    RunBudget,
    RunPlan,
    RunRequest,
    RunTask,
)
from meristem.host_ports import ApprovalOutcome, HostPorts
from meristem.rlm.runner import RLMConfig, run_rlm

pytestmark = pytest.mark.spec("MERISTEM-RUN-R029")

LIMIT = 0.2
LONGER = 0.35


class _Host:
    """Gives places after ``waits`` seconds and counts those that are taken."""

    def __init__(self, *waits: float) -> None:
        self._waits, self.asked, self.taken = list(waits), 0, 0
        self.entered = asyncio.Event()

    @asynccontextmanager
    async def place(self) -> AsyncGenerator[None]:
        self.asked += 1
        self.entered.set()
        await asyncio.sleep(self._waits.pop(0) if self._waits else 0)
        self.taken += 1
        try:
            yield
        finally:
            self.taken -= 1


def _model(*waits: float, answers: float = 0, tool: str = "") -> Any:
    """A model whose requests get their place after ``waits`` and take ``answers``."""
    host, asked = _Host(*waits), 0

    async def answer(_messages: Any, _info: Any) -> ModelResponse:
        nonlocal asked
        asked += 1
        assert host.taken
        await asyncio.sleep(answers)
        if tool and asked == 1:
            return ModelResponse(parts=[ToolCallPart(tool, {})])
        return ModelResponse(parts=[TextPart("done")])

    model = PlacedModel(FunctionModel(answer), host.place)
    return model, host


async def _run(plan: RunPlan, ports: HostPorts | None = None) -> dict[str, Any]:
    request = RunRequest(task="t", ports=ports or HostPorts())
    events = [event async for event in iterate_run(request, plan=plan)]
    return dict(events[-1])


def _plan(model: Any, **more: Any) -> RunPlan:
    budget = RunBudget(timeout_seconds=LIMIT, max_concurrent_requests=4)
    return RunPlan(model=model, steps=("go",), budget=budget, **more)


def _parallel(model: Any) -> RunPlan:
    tasks = (RunTask("a", "a"), RunTask("b", "b"), RunTask("c", "c", ("a", "b")))
    graph = DependencyPlan(tasks, "c", 2, "plan:clock")
    budget = RunBudget(timeout_seconds=LIMIT, max_concurrent_requests=2)
    return RunPlan(model=model, dependency_plan=graph, budget=budget)


TIMED_OUT = "budget: run timed out"
now: Callable[[], float] = lambda: asyncio.get_running_loop().time()  # noqa: E731


async def test_a_run_that_waits_longer_than_its_limit_still_ends_well() -> None:
    model, host = _model(LONGER)
    last = await _run(_plan(model))
    assert last["status"] == "completed", last
    assert host.asked == 1 and host.taken == 0


async def test_only_the_waiting_is_left_out_of_the_limit() -> None:
    model, host = _model(LONGER, answers=5)
    began = now()
    last = await _run(_plan(model))
    assert last["result"]["error"] == TIMED_OUT
    assert LONGER + LIMIT - 0.05 < now() - began < LONGER + LIMIT + 0.4
    assert host.taken == 0


async def test_a_tool_that_hangs_ends_the_run_at_its_limit() -> None:
    tools: FunctionToolset[Any] = FunctionToolset()

    @tools.tool_plain
    async def slow() -> str:
        await asyncio.sleep(5)
        return ""

    model, _ = _model(tool="slow")
    last = await _run(_plan(model, toolsets=(tools,)))
    assert last["result"]["error"] == TIMED_OUT


async def test_a_host_that_gives_no_place_ends_the_run_with_its_reason() -> None:
    @asynccontextmanager
    async def none() -> AsyncGenerator[None]:
        raise RuntimeError("no place at the model")
        yield

    model, _ = _model()
    last = await _run(_plan(PlacedModel(model.wrapped, none)))
    assert last["type"] == "error"
    assert last["error"] == "RuntimeError: no place at the model"


async def test_a_waiting_run_stops_at_once_and_holds_no_place() -> None:
    model, host = _model(60)
    run = asyncio.create_task(_run(_plan(model)))
    await host.entered.wait()
    run.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(run, 1)
    assert host.taken == 0


async def test_parallel_tasks_that_all_wait_stop_the_clock() -> None:
    model, _ = _model(LONGER, LONGER)
    last = await _run(_parallel(model))
    assert last["status"] == "completed", last


async def test_a_waiting_task_does_not_hide_one_that_hangs() -> None:
    model, _ = _model(LONGER, 0, answers=5)
    began = now()
    last = await _run(_parallel(model))
    assert last["result"]["error"] == TIMED_OUT
    assert now() - began < LIMIT + 0.15


async def test_the_wait_for_an_approval_is_no_work() -> None:
    async def person(*_asked: Any) -> ApprovalOutcome:
        await asyncio.sleep(LONGER)
        return ApprovalOutcome("approve", "ada", 1)

    tasks = (
        RunTask("ask", approval={"approver_role": "operator"}),
        RunTask("then", "go", ("ask",)),
    )
    graph = DependencyPlan(tasks, "then", 1, "plan:clock")
    budget = RunBudget(timeout_seconds=LIMIT, max_concurrent_requests=1)
    plan = RunPlan(model=_model()[0], dependency_plan=graph, budget=budget)
    last = await _run(plan, HostPorts(approval=person))
    assert last["status"] == "completed", last


async def test_the_deadline_of_a_shared_budget_moves_too() -> None:
    model, _ = _model(LONGER)
    plan = _plan(model)
    shared = LiveSharedBudget(plan.budget, deadline=now() + LIMIT)
    request = RunRequest(task="t", ports=HostPorts())
    stream = iterate_run(request, plan=plan, shared_execution=shared)
    events = [event async for event in stream]
    assert events[-1]["status"] == "completed", events[-1]


async def test_a_recursive_run_waits_without_losing_time() -> None:
    model, _ = _model(LONGER)
    config = RLMConfig(model=model, timeout_seconds=LIMIT)
    answer = await run_rlm("t", "text", config=config)
    assert answer["ok"], answer


async def test_a_call_outside_of_a_run_takes_a_place_too() -> None:
    model, host = _model()
    result = await Agent(model).run("hi")
    assert result.output == "done" and (host.asked, host.taken) == (1, 0)


async def test_the_held_time_is_that_in_which_nothing_worked() -> None:
    clock = RunClock()
    with clock.waiting():
        await asyncio.sleep(0.05)
        with clock.working():
            held = clock.held_s
            await asyncio.sleep(0.05)
            assert clock.held_s == held
    assert 0.04 < clock.held_s < 0.09
