"""R043.10 dependency publisher coverage on the composed executor path."""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from typing import Any

import ports_support as support
import pytest
from pydantic_ai.messages import ModelResponse, TextPart
from pydantic_ai.models.function import FunctionModel

from meristem.graph import (
    DependencyPlan,
    RunPlan,
    RunStatus,
    RunTask,
    ToolStep,
    ToolStepResult,
    run,
)
from meristem.graph.own_settings import own_budget, own_plan


class Checkpoint:
    admission_identity = "admission/r04310"

    def __init__(self, timeline: list[tuple[str, str, str]]) -> None:
        self.content: str | None = None
        self.timeline = timeline

    async def restore(self) -> str | None:
        return self.content

    async def save(self, content: str) -> None:
        self.content = content
        payload = json.loads(content)
        completed = ",".join(
            sorted(
                key for key, value in payload["task_states"].items() if value == "done"
            )
        )
        self.timeline.append(("checkpoint", payload["phase"], completed))


class Publisher:
    def __init__(
        self,
        timeline: list[tuple[str, str, str]],
        *,
        fail_kind: str | None = None,
    ) -> None:
        self.events: list[tuple[str, dict[str, Any]]] = []
        self.attempts: list[tuple[str, dict[str, Any]]] = []
        self.timeline = timeline
        self.fail_kind = fail_kind

    async def publish(self, kind: str, content: dict[str, Any]) -> None:
        self.attempts.append((kind, content))
        if kind == self.fail_kind:
            raise OSError("private durable backend detail")
        self.events.append((kind, content))
        self.timeline.append(("durable", kind, str(content.get("task_id", ""))))


def _bind(checkpoint: Checkpoint, publisher: Publisher) -> None:
    @asynccontextmanager
    async def checkpoint_scope(request: Any, plan: Any):
        yield checkpoint

    @asynccontextmanager
    async def publisher_scope(request: Any):
        yield publisher

    support.register_run_checkpoint_store(checkpoint_scope)
    support.register_durable_run_event_factory(publisher_scope)


def _plan(model: Any) -> RunPlan:
    return own_plan(
        model=model,
        dependency_plan=DependencyPlan(
            tasks=(
                RunTask("prompt", "prepare"),
                RunTask(
                    "tool",
                    depends_on=("prompt",),
                    call=ToolStep(
                        "host", "lookup", {"value": {"$ref": "steps.prompt.output"}}
                    ),
                ),
                RunTask("final", "finish", depends_on=("tool",)),
            ),
            output_task_id="final",
            max_concurrency=1,
            plan_id="r04310-dependency-events",
        ),
        budget=own_budget(request_limit=8, tool_calls_limit=1),
    )


def _at(
    timeline: list[tuple[str, str, str]],
    source: str,
    kind: str,
    value: str,
) -> int:
    return next(
        index for index, item in enumerate(timeline) if item == (source, kind, value)
    )


@pytest.mark.spec("MERISTEM-RUN-R001.10")
async def test_dependency_events_follow_checkpoint_ack_and_carry_tool_record() -> None:
    timeline: list[tuple[str, str, str]] = []
    checkpoint = Checkpoint(timeline)
    publisher = Publisher(timeline)
    _bind(checkpoint, publisher)
    support.register_run_event_sink(
        lambda event: timeline.append(
            ("run_event", event["type"], str(event.get("task_id", "")))
        )
    )

    async def stream(messages, info):
        prompt = str(messages[-1].parts[-1].content)
        yield "prepared" if prompt.startswith("prepare") else "finished"

    async def caller(server, tool, arguments, task_id):
        assert (server, tool, task_id) == ("host", "lookup", "tool")
        return ToolStepResult(result={"value": arguments["value"]})

    support.register_tool_caller(caller)
    result = await run(
        support.request(task="dag", run_id="r04310-dependency-run"),
        plan=_plan(FunctionModel(stream_function=stream)),
    )

    assert result.status is RunStatus.COMPLETED
    assert result.output == "finished"
    assert [kind for kind, _ in publisher.events] == [
        "text_delta",
        "state",
        "tool_call",
        "tool_result",
        "text_delta",
        "state",
    ]
    tool_result = next(
        content for kind, content in publisher.events if kind == "tool_result"
    )
    assert tool_result["task_id"] == "tool"
    assert tool_result["arguments"] == {"value": "prepared"}
    assert tool_result["result"] == {"value": "prepared"}
    assert tool_result["outcome"] == "ok"

    prompt_state = _at(timeline, "durable", "state", "prompt")
    prompt_ack = next(
        index
        for index, item in enumerate(timeline)
        if item[0:2] == ("checkpoint", "completed") and "prompt" in item[2]
    )
    assert prompt_ack < prompt_state

    tool_call = _at(timeline, "durable", "tool_call", "tool")
    tool_result_index = _at(timeline, "durable", "tool_result", "tool")
    tool_started = _at(timeline, "run_event", "task_started", "tool")
    tool_inflight = next(
        index
        for index, item in enumerate(timeline)
        if item[0:2] == ("checkpoint", "step_inflight") and index < tool_started
    )
    tool_ack = next(
        index
        for index, item in enumerate(timeline)
        if item[0:2] == ("checkpoint", "completed") and "tool" in item[2]
    )
    tool_terminal = _at(timeline, "run_event", "task_completed", "tool")
    assert tool_inflight < tool_started < tool_call < tool_ack < tool_result_index
    assert tool_result_index < tool_terminal


@pytest.mark.spec("MERISTEM-RUN-R001.14")
async def test_dependency_events_keep_step_keys_and_dependency_edges_distinct() -> None:
    events: list[dict[str, Any]] = []
    support.register_run_event_sink(events.append)

    async def stream(messages, info):
        return ModelResponse(parts=[TextPart(str(messages[-1].parts[-1].content))])

    plan = own_plan(
        model=FunctionModel(stream),
        dependency_plan=DependencyPlan(
            tasks=(
                RunTask("same-name", "first"),
                RunTask("peer", "peer"),
                RunTask("join", "join", ("same-name", "peer")),
            ),
            output_task_id="join",
            plan_id="r04314-plan",
        ),
    )
    result = await run(
        support.request(task="dag", run_id="r04314-run"),
        plan=plan,
    )

    assert result.status is RunStatus.COMPLETED
    joined = [event for event in events if event.get("task_id") == "join"]
    assert joined and all(event["node_kind"] == "step" for event in joined)
    relationships = joined[0]["lineage_relationships"]
    assert {edge["type"] for edge in relationships} == {"dependency"}
    assert {edge["target"]["local_id"] for edge in relationships} == {"join"}
    assert {edge["source"]["local_id"] for edge in relationships} == {
        "same-name",
        "peer",
    }
    assert len({edge["edge_id"] for edge in relationships}) == 2


@pytest.mark.spec("MERISTEM-RUN-R001.10")
async def test_dependency_failed_result_publication_effect_runs_once_and_restart_skips() -> (
    None
):
    timeline: list[tuple[str, str, str]] = []
    checkpoint = Checkpoint(timeline)
    publisher = Publisher(timeline, fail_kind="tool_result")
    _bind(checkpoint, publisher)
    effects: list[str] = []

    async def caller(server, tool, arguments, task_id):
        effects.append(task_id)
        return ToolStepResult(result="done")

    support.register_tool_caller(caller)
    plan = own_plan(
        model=FunctionModel(lambda messages, info: "unused"),
        dependency_plan=DependencyPlan(
            tasks=(RunTask("tool", call=ToolStep("host", "effect")),),
            output_task_id="tool",
            max_concurrency=1,
            plan_id="r04310-failed-result",
        ),
        budget=own_budget(request_limit=2, tool_calls_limit=1),
    )
    request = support.request(task="tool", run_id="r04310-failed-result-run")

    first = await run(request, plan=plan)
    assert first.status is RunStatus.FAILED
    assert first.error == "RuntimeError: durable run event publication failed"
    assert effects == ["tool"]
    assert [kind for kind, _ in publisher.attempts] == ["tool_call", "tool_result"]
    # The ACK snapshot records the run state exactly (R084.4): the run was
    # still Running when the step's effect was acknowledged; no terminal
    # state is inferred.  The restored run re-enters and finishes.
    payload = json.loads(checkpoint.content or "null")
    assert payload["run_status"] == "running"
    assert payload["task_states"] == {"tool": "done"}

    second = await run(request, plan=plan)
    assert second.status is RunStatus.COMPLETED
    assert effects == ["tool"]
    assert [kind for kind, _ in publisher.attempts] == ["tool_call", "tool_result"]


@pytest.mark.spec("MERISTEM-RUN-R001.10")
async def test_publisher_scope_closes_when_run_is_cancelled() -> None:
    entered = asyncio.Event()
    closed = asyncio.Event()
    publisher = Publisher([])

    @asynccontextmanager
    async def scope(request):
        entered.set()
        try:
            yield publisher
        finally:
            closed.set()

    support.register_durable_run_event_factory(scope)

    async def stream(messages, info):
        await asyncio.Event().wait()
        yield "unreachable"

    task = asyncio.create_task(
        run(
            support.request(task="wait", run_id="r04310-cancel-run"),
            plan=own_plan(model=FunctionModel(stream_function=stream), steps=("wait",)),
        )
    )
    await asyncio.wait_for(entered.wait(), timeout=1)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert closed.is_set()
    assert publisher.events == []


@pytest.mark.spec("MERISTEM-RUN-R001.10")
async def test_concurrent_tool_results_follow_declaration_and_checkpoint_order() -> (
    None
):
    timeline: list[tuple[str, str, str]] = []
    checkpoint = Checkpoint(timeline)
    publisher = Publisher(timeline)
    _bind(checkpoint, publisher)
    support.register_run_event_sink(
        lambda event: timeline.append(
            ("run_event", event["type"], str(event.get("task_id", "")))
        )
    )
    a_started = asyncio.Event()
    b_finished = asyncio.Event()
    release_a = asyncio.Event()

    async def stream(messages, info):
        yield "joined"

    async def caller(server, tool, arguments, task_id):
        assert server == "host"
        if task_id == "A":
            a_started.set()
            await release_a.wait()
        else:
            assert task_id == "B"
            b_finished.set()
        return ToolStepResult(result=task_id)

    support.register_tool_caller(caller)
    plan = own_plan(
        model=FunctionModel(stream_function=stream),
        dependency_plan=DependencyPlan(
            tasks=(
                RunTask("A", call=ToolStep("host", "slow")),
                RunTask("B", call=ToolStep("host", "fast")),
                RunTask("final", "join", depends_on=("A", "B")),
            ),
            output_task_id="final",
            max_concurrency=2,
            plan_id="r04310-concurrent-order",
        ),
        budget=own_budget(request_limit=4, tool_calls_limit=2),
    )

    task = asyncio.create_task(
        run(
            support.request(task="concurrent", run_id="r04310-concurrent-run"),
            plan=plan,
        )
    )
    await asyncio.wait_for(b_finished.wait(), timeout=1)
    assert a_started.is_set()
    assert [
        content["task_id"]
        for kind, content in publisher.events
        if kind == "tool_result"
    ] == []
    release_a.set()
    result = await asyncio.wait_for(task, timeout=1)

    assert result.status is RunStatus.COMPLETED
    assert result.output == "joined"
    assert [
        content["task_id"] for kind, content in publisher.events if kind == "tool_call"
    ] == ["A", "B"]
    assert [
        content["task_id"]
        for kind, content in publisher.events
        if kind == "tool_result"
    ] == ["A", "B"]
    result_a = _at(timeline, "durable", "tool_result", "A")
    result_b = _at(timeline, "durable", "tool_result", "B")
    terminal_a = _at(timeline, "run_event", "task_completed", "A")
    terminal_b = _at(timeline, "run_event", "task_completed", "B")
    ack_a = next(
        index
        for index, item in enumerate(timeline)
        if item[0] == "checkpoint" and item[2] == "A"
    )
    ack_b = next(
        index
        for index, item in enumerate(timeline)
        if item[0] == "checkpoint" and item[2] == "A,B" and index < result_b
    )
    assert ack_a < result_a < terminal_a
    assert ack_b < result_b < terminal_b
    assert result_a < terminal_a < ack_b < result_b < terminal_b


@pytest.mark.spec("MERISTEM-RUN-R001.10")
async def test_failed_tool_call_publication_suppresses_concurrent_terminals() -> None:
    timeline: list[tuple[str, str, str]] = []

    class FailA(Publisher):
        async def publish(self, kind: str, content: dict[str, Any]) -> None:
            if kind == "tool_call" and content.get("task_id") == "A":
                self.attempts.append((kind, content))
                raise OSError("private durable backend detail")
            await super().publish(kind, content)

    publisher = FailA(timeline)
    _bind(Checkpoint(timeline), publisher)
    support.register_run_event_sink(
        lambda event: timeline.append(
            ("run_event", event["type"], str(event.get("task_id", "")))
        )
    )
    b_started = asyncio.Event()
    effects: list[str] = []

    async def stream(messages, info):
        yield "unreachable"

    async def caller(server, tool, arguments, task_id):
        assert task_id == "B"
        effects.append(task_id)
        b_started.set()
        await asyncio.Event().wait()

    support.register_tool_caller(caller)
    plan = own_plan(
        model=FunctionModel(stream_function=stream),
        dependency_plan=DependencyPlan(
            tasks=(
                RunTask("A", call=ToolStep("host", "first")),
                RunTask("B", call=ToolStep("host", "second")),
                RunTask("final", "join", depends_on=("A", "B")),
            ),
            output_task_id="final",
            max_concurrency=2,
            plan_id="r04310-call-publication-failure",
        ),
        budget=own_budget(request_limit=2, tool_calls_limit=2),
    )

    result_task = asyncio.create_task(
        run(
            support.request(
                task="publication-failure", run_id="r04310-call-failure-run"
            ),
            plan=plan,
        )
    )
    await asyncio.wait_for(b_started.wait(), timeout=1)
    result = await asyncio.wait_for(result_task, timeout=1)

    assert result.status is RunStatus.FAILED
    assert result.error == "RuntimeError: durable run event publication failed"
    assert effects == ["B"]
    assert [kind for kind, _ in publisher.attempts] == ["tool_call", "tool_call"]
    assert not any(kind == "tool_result" for kind, _ in publisher.events)
    assert not any(
        source == "checkpoint" and kind == "completed" for source, kind, _ in timeline
    )
    assert not any(
        source == "run_event"
        and kind in {"task_failed", "task_cancelled", "task_blocked"}
        for source, kind, _ in timeline
    )
