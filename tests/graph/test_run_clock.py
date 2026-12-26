"""The time limit of a run counts work, and no waiting for a place or for a person."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Callable, Generator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import replace
from typing import Any

import program_support
import pytest
from pydantic_ai import Agent, FunctionToolset
from pydantic_ai.messages import ModelResponse, TextPart
from pydantic_ai.models.function import FunctionModel

from meristem.graph import dependency
from meristem.graph.budget import LiveSharedBudget
from meristem.graph.executor import AgentRunExecutor, iterate_run
from meristem.graph.own_settings import own_budget, own_plan
from meristem.graph.run_clock import PlacedModel, RunClock, ToolWork
from meristem.graph.state import (
    DependencyPlan,
    RunPlan,
    RunRequest,
    RunTask,
)
from meristem.host_ports import ApprovalOutcome, HostPorts
from meristem.rlm.runner import config_of, run_rlm

pytestmark = pytest.mark.spec("MERISTEM-RUN-R029")

LIMIT = 0.2
LONGER = 0.35


@pytest.fixture(autouse=True)
async def own_time(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A loop whose time goes on only while nothing works, so a busy machine is no fault.

    A test with a loop in another thread has the real time, as one can not see the other.
    """
    if "another_loop" in request.node.name:
        return
    loop: Any = asyncio.get_running_loop()
    time, select = loop.time(), loop._selector.select
    outside = program_support.WorkOutside(monkeypatch)

    def wait(timeout: float | None) -> Any:
        nonlocal time
        if outside:
            return select(0 if timeout == 0 else None)
        ready = select(0 if timeout is not None else None)
        if not ready and timeout:
            time += timeout
        return ready

    monkeypatch.setattr(loop, "time", lambda: time)
    monkeypatch.setattr(loop._selector, "select", wait)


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
            return ModelResponse(parts=[program_support.call(tool, {})])
        return ModelResponse(parts=[TextPart("done")])

    model = PlacedModel(FunctionModel(answer), host.place)
    return model, host


async def _run(plan: RunPlan, ports: HostPorts | None = None) -> dict[str, Any]:
    request = RunRequest(task="t", ports=ports or HostPorts())
    events = [event async for event in iterate_run(request, plan=plan)]
    return dict(events[-1])


def _plan(model: Any, **more: Any) -> RunPlan:
    budget = own_budget(timeout_seconds=LIMIT, max_concurrent_requests=4)
    return own_plan(model=model, steps=("go",), budget=budget, **more)


def _parallel(model: Any) -> RunPlan:
    tasks = (RunTask("a", "a"), RunTask("b", "b"), RunTask("c", "c", ("a", "b")))
    graph = DependencyPlan(tasks, "c", 2, "plan:clock")
    budget = own_budget(timeout_seconds=LIMIT, max_concurrent_requests=2)
    return own_plan(model=model, dependency_plan=graph, budget=budget)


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
    budget = own_budget(timeout_seconds=LIMIT, max_concurrent_requests=1)
    plan = own_plan(model=_model()[0], dependency_plan=graph, budget=budget)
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
    config = config_of(own_plan(model=model), timeout_seconds=LIMIT)
    answer = await run_rlm("t", "text", config=config)
    assert answer["ok"], answer


async def test_a_call_outside_of_a_run_takes_a_place_too() -> None:
    model, host = _model()
    result = await Agent(model).run("hi")
    assert result.output == "done" and (host.asked, host.taken) == (1, 0)


async def test_the_held_time_is_that_in_which_nothing_worked() -> None:
    clock = RunClock()
    async with clock.limited(asyncio.timeout(5)):
        with clock.waiting():
            await asyncio.sleep(0.05)
            with clock.task():
                held = clock.held_s
                await asyncio.sleep(0.05)
                assert clock.held_s == held
        assert 0.04 < clock.held_s < 0.09


async def test_a_place_that_is_never_given_ends_the_run_with_its_own_reason() -> None:
    model, host = _model(60)
    plan = _plan(model)
    plan = replace(plan, budget=replace(plan.budget, max_held_seconds=LIMIT))
    began = now()
    last = await _run(plan)
    assert last["result"]["error"] == "budget: run waited too long"
    assert LIMIT <= now() - began < LIMIT * 3 and host.taken == 0


async def test_all_the_waiting_of_a_run_has_one_bound() -> None:
    held = LIMIT
    model, _ = _model(LIMIT * 0.7, LIMIT * 0.7, tool="tick")
    tools: FunctionToolset[Any] = FunctionToolset()

    @tools.tool_plain
    async def tick() -> str:
        return "tock"

    plan = _plan(model, toolsets=(tools,))
    plan = replace(plan, budget=replace(plan.budget, max_held_seconds=held))
    assert (await _run(plan))["result"]["error"] == "budget: run waited too long"


async def test_a_parallel_plan_that_only_waits_ends_with_the_same_reason() -> None:
    plan = _parallel(_model(60, 60)[0])
    plan = replace(plan, budget=replace(plan.budget, max_held_seconds=LIMIT))
    assert (await _run(plan))["result"]["error"] == "budget: run waited too long"


async def test_an_approval_whose_host_never_answers_ends_after_its_own_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(dependency, "APPROVAL_MARGIN_S", 0.05)

    async def nobody(*_args: Any) -> ApprovalOutcome:
        await asyncio.sleep(60)
        raise AssertionError

    task = RunTask("a", approval={"approver_role": "lead", "timeout_s": 1})
    graph = DependencyPlan((task,), "a", 1, "plan:clock")
    # The approval may take longer than the run may wait for a place.
    budget = own_budget(timeout_seconds=LIMIT, max_held_seconds=LIMIT)
    plan = own_plan(model=_model()[0], dependency_plan=graph, budget=budget)
    began = now()
    last = await _run(plan, HostPorts(approval=nobody))
    assert "without an answer of its host" in str(last), last
    assert now() - began > 1


def _with_approvals(*names: str, model: Any = None, **budget: float) -> Any:
    """Approval steps beside each other, and one more step where there is a model."""
    steps = [
        RunTask(name, approval={"approver_role": "lead", "timeout_s": 5})
        for name in names
    ]
    if model is not None:
        steps.append(RunTask("m", "m"))
    last = RunTask("end", "end", tuple(step.task_id for step in steps))
    graph = DependencyPlan((*steps, last), "end", 3, "plan:clock")
    return own_plan(
        model=model or _model()[0],
        dependency_plan=graph,
        budget=own_budget(timeout_seconds=LIMIT, **budget),
    )


def _person(seconds: float) -> HostPorts:
    async def answers(*_args: Any) -> ApprovalOutcome:
        await asyncio.sleep(seconds)
        return ApprovalOutcome("approve", "ada", 1)

    return HostPorts(approval=answers)


async def test_a_place_that_is_never_given_ends_the_run_beside_an_approval() -> None:
    plan = _with_approvals("a", model=_model(60)[0], max_held_seconds=LIMIT)
    began = now()
    last = await _run(plan, _person(3))
    assert last["result"]["error"] == "budget: run waited too long", last
    assert now() - began < 1.5


async def test_the_time_of_approvals_does_not_count_as_waiting_for_a_place() -> None:
    plan = _with_approvals("a", "b", max_held_seconds=LIMIT)
    last = await _run(plan, _person(LONGER))
    assert last["result"]["error"] is None, last["result"]["error"]


async def test_an_operator_can_bound_all_the_time_that_a_run_is_open() -> None:
    plan = _with_approvals("a", max_open_seconds=LIMIT)
    began = now()
    last = await _run(plan, _person(3))
    assert last["result"]["error"] == "budget: run was open too long", last
    assert LIMIT <= now() - began < 1.5


@pytest.mark.parametrize("value", [float("nan"), float("inf"), -1, True, "5"])
@pytest.mark.parametrize("name", ["max_held_seconds", "max_open_seconds"])
def test_a_time_that_is_no_number_is_refused_before_a_run(
    name: str, value: Any
) -> None:
    plan = own_plan(model=None)
    for record in (plan.budget, config_of(plan)):
        with pytest.raises(ValueError, match=f"{name} must be a finite number"):
            replace(record, **{name: value})


async def test_an_inner_run_in_another_loop_counts_as_work() -> None:
    """Its clock is that of another thread, so nothing of it can be told."""
    clock = RunClock()
    async with clock.limited(asyncio.timeout(5)):
        with clock.tool():
            work = ToolWork(clock)

            async def inner() -> None:
                with RunClock(outer=work).waiting():
                    await asyncio.sleep(0.1)

            await asyncio.to_thread(asyncio.run, inner())
        assert clock.held_s == 0


async def test_the_shared_deadline_counts_for_a_run_that_waited_beside_a_working_one() -> (
    None
):
    waits, works = _model(LIMIT / 2, answers=5)[0], _model(answers=5)[0]
    budget = own_budget(timeout_seconds=LIMIT, max_concurrent_requests=4)
    shared = LiveSharedBudget(budget, deadline=now() + LIMIT)
    ends: dict[str, float] = {}

    async def one(name: str, model: Any) -> None:
        plan = replace(_plan(model), budget=budget)
        run = iterate_run(RunRequest(task="t"), plan=plan, shared_execution=shared)
        async for _event in run:
            pass
        ends[name] = now()

    began = now()
    await asyncio.gather(one("waits", waits), one("works", works))
    assert ends["works"] - began < LIMIT * 1.4
    # Its own time would last LIMIT / 2 longer; the shared one did not move.
    assert ends["waits"] - began < LIMIT * 1.4


async def test_work_beside_a_waiting_task_that_is_no_request_and_no_tool_counts() -> (
    None
):
    async def decide(*_args: Any, **_kwargs: Any) -> Any:
        await asyncio.sleep(5)

    tasks = (
        RunTask("a", "a"),
        RunTask("d", decision={"decision_iri": "urn:dmn:x", "inputs": []}),
        RunTask("c", "c", ("a", "d")),
    )
    graph = DependencyPlan(tasks, "c", 2, "plan:clock")
    budget = own_budget(timeout_seconds=LIMIT, max_concurrent_requests=2)
    plan = own_plan(model=_model(3)[0], dependency_plan=graph, budget=budget)
    began = now()
    last = await _run(plan, HostPorts(decision=decide))
    assert last["result"]["error"] == TIMED_OUT, last
    assert now() - began < LIMIT * 3


async def test_a_wait_that_outlives_its_run_changes_nothing() -> None:
    clock = RunClock()
    waits = clock.waiting()
    async with clock.limited(asyncio.timeout(LIMIT)):
        waits.__enter__()
    waits.__exit__(None, None, None)

    clock = RunClock()
    with pytest.raises(TimeoutError):
        async with clock.limited(asyncio.timeout(0.01)):
            try:
                await asyncio.sleep(1)
            finally:
                with clock.waiting():
                    await asyncio.sleep(0)


# --- a run that starts other runs from its tool ---


class _Works:
    """The host's side: it keeps the work of the tool that is under way."""

    def __init__(self) -> None:
        self.current: list[Any] = []
        self.ended: list[Any] = []

    @contextmanager
    def scope(self, work: Any) -> Generator[None]:
        self.current.append(work)
        try:
            yield
        finally:
            self.current.remove(work)


def _lead(*inner: Any, model: Any = None) -> tuple[Any, Any]:
    """A run whose one tool starts a run for each model of ``inner``, all at once."""
    works = _Works()

    async def delegate() -> str:
        work = works.current[-1]

        async def sub(own: Any) -> str:
            plan = replace(_plan(own), budget=own_budget(timeout_seconds=30))
            request = RunRequest(task="t", ports=HostPorts(), outer=work)
            events = [event async for event in iterate_run(request, plan=plan)]
            works.ended.append(events[-1]["status"])
            return "done"

        return ",".join(await asyncio.gather(*map(sub, inner)))

    plan = _plan(
        model or _model(tool="delegate")[0], toolsets=(FunctionToolset([delegate]),)
    )
    return plan, HostPorts(tool_scope=works.scope)


async def test_a_lead_loses_no_time_while_its_sub_agents_only_wait() -> None:
    waits = [_model(LIMIT * 2)[0], _model(LIMIT * 2)[0]]
    assert (await _run(*_lead(*waits)))["status"] == "completed"


async def test_a_run_of_the_executor_follows_the_tool_that_started_it() -> None:
    works = _Works()

    async def delegate() -> str:
        plan = replace(
            _plan(_model(LIMIT * 2)[0]), budget=own_budget(timeout_seconds=30)
        )
        executor = AgentRunExecutor(ports=HostPorts())
        work = works.current[-1]
        return str(
            await executor.execute_agent(RunRequest(task="t"), plan=plan, outer=work)
        )

    plan = _plan(_model(tool="delegate")[0], toolsets=(FunctionToolset([delegate]),))
    ended = await _run(plan, HostPorts(tool_scope=works.scope))
    assert ended["status"] == "completed"


async def test_a_sub_agent_that_hangs_ends_its_lead_though_another_one_waits() -> None:
    plan, ports = _lead(_model(LIMIT * 20)[0], _model(answers=LIMIT * 20)[0])
    started = now()
    assert (await _run(plan, ports))["result"]["error"] == TIMED_OUT
    assert now() - started < LIMIT * 5


async def test_the_wait_of_a_sub_agent_of_a_sub_agent_reaches_the_lead() -> None:
    works = _Works()

    async def middle() -> str:
        plan, ports = _lead(_model(LIMIT * 2)[0])
        plan = replace(plan, budget=own_budget(timeout_seconds=30))
        request = RunRequest(task="t", ports=ports, outer=works.current[-1])
        return str([event async for event in iterate_run(request, plan=plan)][-1])

    plan = _plan(_model(tool="middle")[0], toolsets=(FunctionToolset([middle]),))
    ended = await _run(plan, HostPorts(tool_scope=works.scope))
    assert ended["status"] == "completed"


async def test_a_tool_that_hangs_after_its_sub_agent_ended_ends_the_run() -> None:
    works = _Works()

    async def slow() -> str:
        work = works.current[-1]
        request = RunRequest(task="t", ports=HostPorts(), outer=work)
        async for _event in iterate_run(request, plan=_plan(_model(LIMIT)[0])):
            pass
        await asyncio.sleep(LIMIT * 20)
        return "late"

    plan = _plan(_model(tool="slow")[0], toolsets=(FunctionToolset([slow]),))
    ended = await _run(plan, HostPorts(tool_scope=works.scope))
    assert ended["result"]["error"] == TIMED_OUT


@pytest.mark.parametrize("streamed", [False, True])
async def test_a_lead_holds_no_place_while_its_two_sub_agents_need_the_only_one(
    streamed: bool,
) -> None:
    only, answered = asyncio.Lock(), 0

    @asynccontextmanager
    async def place() -> AsyncGenerator[None]:
        nonlocal answered
        async with only:
            answered += 1
            yield

    async def lead(messages: Any, _info: Any) -> ModelResponse:
        await asyncio.sleep(0.01)
        first = len(messages) == 1
        part = program_support.call("delegate", {}) if first else TextPart("done")
        return ModelResponse(parts=[part])

    async def lead_stream(messages: Any, info: Any) -> AsyncGenerator[Any]:
        part = (await lead(messages, info)).parts[0]
        if isinstance(part, TextPart):
            yield part.content
        else:
            yield {0: program_support.streamed("delegate", "{}", tool_call_id="call")}

    async def sub(_messages: Any, _info: Any) -> ModelResponse:
        await asyncio.sleep(0.01)
        return ModelResponse(parts=[TextPart("done")])

    async def watch(_event: Any) -> None:
        return None

    subs = [PlacedModel(FunctionModel(sub), place) for _ in range(2)]
    model = PlacedModel(FunctionModel(lead, stream_function=lead_stream), place)
    plan, ports = _lead(*subs, model=model)
    request = RunRequest(task="t", ports=ports)
    observer = watch if streamed else None
    async with asyncio.timeout(5):
        run = iterate_run(request, plan=plan, stream_observer=observer)
        ended = [event async for event in run][-1]
    assert ended["status"] == "completed", ended
    assert answered == 4 and not only.locked()
