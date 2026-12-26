"""Behaviour of the recursive run loop (meristem.rlm)."""

from __future__ import annotations

import asyncio

import ports_support as support
import program_support
import pytest
from pydantic_ai.messages import ModelResponse, TextPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.models.test import TestModel

import meristem.rlm.runner as rlm_runner
from meristem import host_ports
from meristem.graph.live_events import LineageBinding
from meristem.graph.own_settings import own_budget, own_plan
from meristem.rlm import SandboxFatalError, classify_failure, run_rlm
from meristem.rlm.runner import config_of
from meristem.rlm.telemetry import dominant_failure


class SandboxRejected(Exception):
    pass


# spec: MERISTEM-RUN-R001.3
@pytest.mark.parametrize(
    ("exc", "expected"),
    [
        (SandboxFatalError("x"), "sandbox_fatal"),
        (TimeoutError(), "host_tool_timeout"),
        (SandboxRejected("x"), "sandbox_escalated"),
        ("subprocess has been killed", "sandbox_fatal"),
        ("sandbox timeout", "sandbox_exec_timeout"),
        ("tool timeout", "host_tool_timeout"),
        ("SyntaxError: bad", "model_generated_bad_code"),
        ("output rejected", "evaluator_reject"),
        ("??", "unknown"),
    ],
)
def test_failures_are_classified(exc, expected):
    assert classify_failure(exc) == expected


def test_dominant_failure_follows_precedence():
    assert dominant_failure(["evaluator_reject", "sandbox_fatal"]) == "sandbox_fatal"
    assert dominant_failure([]) == "unknown"


def scripted(*calls: tuple[str, dict]) -> FunctionModel:
    """Make each tool call in turn (per run), then answer with the last return."""

    def fn(messages, info: AgentInfo) -> ModelResponse:
        returns = [
            p
            for m in messages
            for p in m.parts
            if getattr(p, "part_kind", "") == "tool-return"
        ]
        if len(returns) < len(calls):
            name, args = calls[len(returns)]
            return ModelResponse(parts=[program_support.call(name, args)])
        return ModelResponse(
            parts=[TextPart(str(returns[-1].content) if returns else "done")]
        )

    return FunctionModel(fn)


# spec: MERISTEM-RUN-R001.3
async def test_root_reads_slices_and_recurses():
    root = scripted(
        ("read_input", {"start": 2, "end": 5}), ("sub_query", {"question": "q"})
    )
    child = TestModel(call_tools=[], custom_output_text="child-answer")
    out = await run_rlm(
        "t",
        "abcdefgh",
        config=config_of(own_plan(model=root), sub_model=child),
        ports=support.PORTS,
    )
    assert out["ok"] and out["result"] == "child-answer"
    assert out["usage"]["requests"] >= 3 and out["max_depth"] == 3


@pytest.mark.spec("MERISTEM-RUN-R001.14")
async def test_recursive_lineage_requires_explicit_child_identity_and_preserves_edges(
    events,
):
    def root(messages, info):
        if any(
            getattr(part, "part_kind", "") == "tool-return"
            for part in messages[-1].parts
        ):
            return ModelResponse(parts=[TextPart("root-answer")])
        return ModelResponse(
            parts=[program_support.call("sub_query", {"question": "child"})]
        )

    def child(messages, info):
        if any(
            getattr(part, "part_kind", "") == "tool-return"
            for part in messages[-1].parts
        ):
            return ModelResponse(parts=[TextPart("child-answer")])
        return ModelResponse(
            parts=[program_support.call("sub_query", {"question": "grandchild"})]
        )

    identities = iter(
        (
            LineageBinding(
                "child-run",
                "run",
                "same-name",
                plan_id="plan",
                parent_run_id="root-run",
                parent_node="same-name",
            ),
            LineageBinding(
                "grandchild-run",
                "run",
                "same-name",
                plan_id="plan",
                parent_run_id="child-run",
                parent_node="same-name",
            ),
        )
    )

    def child_identity(parent, question):
        return next(identities)

    result = await run_rlm(
        "root",
        config=config_of(
            own_plan(model=FunctionModel(root)),
            sub_model=FunctionModel(child),
            max_depth=3,
        ),
        lineage=LineageBinding("root-run", "run", "same-name", plan_id="plan"),
        child_identity_provider=child_identity,
        ports=support.PORTS,
    )

    assert result["ok"] and result["result"] == "root-answer"
    starts = [event for event in events if event["type"] == "run_started"]
    spawns = [event for event in events if event["type"] == "child_spawned"]
    assert [event["run_id"] for event in starts] == ["root-run"]
    assert [event["run_id"] for event in spawns] == ["root-run", "child-run"]
    assert spawns[0]["lineage_relationships"][0]["type"] == "spawn"
    assert spawns[0]["lineage_relationships"][0]["target"]["run_id"] == ("child-run")
    assert spawns[1]["lineage_relationships"][0]["target"]["run_id"] == (
        "grandchild-run"
    )
    assert starts[0]["event_id"] != spawns[0]["event_id"]


@pytest.mark.spec("MERISTEM-RUN-R001.14")
@pytest.mark.parametrize(
    "child_identity_provider",
    [None, lambda parent, question: None],
    ids=["provider-absent", "provider-refuses"],
)
async def test_recursive_lineage_refuses_missing_identity_before_dispatch(
    events, child_identity_provider
):
    def root(messages, info):
        if any(
            getattr(part, "part_kind", "") == "tool-return"
            for part in messages[-1].parts
        ):
            return ModelResponse(parts=[TextPart("done")])
        return ModelResponse(
            parts=[program_support.call("sub_query", {"question": "child"})]
        )

    child_calls = []

    def child(messages, info):
        child_calls.append(messages)
        return ModelResponse(parts=[TextPart("child")])

    result = await run_rlm(
        "root",
        config=config_of(
            own_plan(model=FunctionModel(root)),
            sub_model=FunctionModel(child),
        ),
        lineage=LineageBinding("root-run", "run", "root"),
        child_identity_provider=child_identity_provider,
        ports=support.PORTS,
    )

    assert not result["ok"]
    assert "lineage-bound child requires" in result["error"]
    assert child_calls == []
    assert [event["type"] for event in events] == ["run_started"]


# spec: MERISTEM-RUN-R001.3
async def test_read_input_is_capped_by_the_slice_limit():
    root = scripted(("read_input", {"start": 0, "end": 100}))
    out = await run_rlm(
        "t",
        "x" * 50,
        config=config_of(own_plan(model=root), max_slice_chars=4),
        ports=support.PORTS,
    )
    assert out["result"] == "xxxx"


# spec: MERISTEM-RUN-R001.3
@pytest.mark.parametrize("max_depth", [0, 1])
async def test_recursion_stops_at_max_depth(max_depth):
    root = scripted(("sub_query", {"question": "q"}))
    out = await run_rlm(
        "t",
        "abc",
        config=config_of(own_plan(model=root), max_depth=max_depth),
        ports=support.PORTS,
    )
    assert out["result"] == "refused: maximum recursion depth reached"


async def test_model_failure_returns_a_typed_failure():
    def boom(messages, info):
        raise RuntimeError("sandbox timeout")

    out = await run_rlm(
        "t", config=config_of(own_plan(model=FunctionModel(boom))), ports=support.PORTS
    )
    assert (out["ok"], out["failure_class"]) == (False, "sandbox_exec_timeout")


# spec: MERISTEM-RUN-R001.3
async def test_fatal_failure_propagates():
    def boom(messages, info):
        raise SandboxFatalError("dead")

    with pytest.raises(SandboxFatalError):
        await run_rlm(
            "t",
            config=config_of(own_plan(model=FunctionModel(boom))),
            ports=support.PORTS,
        )


# spec: MERISTEM-RUN-R001.3
async def test_without_a_model_the_host_plan_supplies_it():
    support.register_run_decision_provider(
        lambda req: own_plan(
            model=TestModel(call_tools=[], custom_output_text=req.agent_name)
        )
    )
    out = await run_rlm("t", ports=support.PORTS)
    assert out["result"] == "rlm"


async def test_without_any_model_the_run_fails():
    out = await run_rlm("t", ports=support.PORTS)
    assert out["ok"] is False and "no model" in out["error"]


# spec: MERISTEM-RUN-R001.7
async def test_recursive_requests_refill_slots_without_holding_parent_permits():
    import asyncio

    started = {key: asyncio.Event() for key in ("A", "B", "C")}
    release = {key: asyncio.Event() for key in started}
    release["B"].set()
    active = peak = 0
    timeline = []

    async def root(messages, info):
        if any(
            getattr(p, "part_kind", "") == "tool-return" for p in messages[-1].parts
        ):
            return ModelResponse(parts=[TextPart("joined")])
        return ModelResponse(
            parts=[
                program_support.together(
                    *(("sub_query", {"question": key}) for key in started)
                )
            ]
        )

    async def child(messages, info):
        nonlocal active, peak
        key = messages[-1].parts[-1].content.split("\n", 1)[0]
        active += 1
        peak = max(active, peak)
        timeline.append((key, "start"))
        started[key].set()
        try:
            await release[key].wait()
            timeline.append((key, "end"))
            return ModelResponse(parts=[TextPart(key)])
        finally:
            active -= 1

    await program_support.ready_workers(support.PORTS, 3)
    parent = asyncio.create_task(
        run_rlm(
            "root",
            config=config_of(
                own_plan(model=FunctionModel(root)),
                sub_model=FunctionModel(child),
                max_concurrent_requests=2,
            ),
            ports=support.PORTS,
        )
    )
    try:
        await asyncio.wait_for(started["C"].wait(), 0.5)
        assert ("A", "end") not in timeline
        assert peak == 2 and not parent.done()
        release["A"].set()
        release["C"].set()
        result = await parent
    finally:
        if not parent.done():
            parent.cancel()
        await asyncio.gather(parent, return_exceptions=True)
    assert result["ok"] and result["result"] == "joined"
    assert result["usage"]["requests"] == 5
    assert active == 0


# spec: MERISTEM-RUN-R001.7
@pytest.mark.parametrize("cancel", [False, True])
async def test_nested_recursion_capacity_one_finishes_or_drains_on_cancel(cancel):
    import asyncio

    deepest = asyncio.Event()
    release = asyncio.Event()
    drained = asyncio.Event()
    if not cancel:
        release.set()

    async def model(messages, info):
        if any(
            getattr(p, "part_kind", "") == "tool-return" for p in messages[-1].parts
        ):
            return ModelResponse(parts=[TextPart("done")])
        key = messages[-1].parts[-1].content.split("\n", 1)[0]
        if key in ("root", "child"):
            return ModelResponse(
                parts=[
                    program_support.call(
                        "sub_query", {"question": "child" if key == "root" else "leaf"}
                    )
                ]
            )
        deepest.set()
        try:
            await release.wait()
            return ModelResponse(parts=[TextPart("leaf answer")])
        finally:
            drained.set()

    await program_support.ready_workers(support.PORTS, 3)
    parent = asyncio.create_task(
        run_rlm(
            "root",
            config=config_of(
                own_plan(model=FunctionModel(model)),
                max_concurrent_requests=1,
            ),
            ports=support.PORTS,
        )
    )
    await asyncio.wait_for(deepest.wait(), 0.5)
    if cancel:
        parent.cancel()
        with pytest.raises(asyncio.CancelledError):
            await parent
    else:
        result = await asyncio.wait_for(parent, 0.5)
        assert result["ok"] and result["usage"]["requests"] == 5
    assert drained.is_set()


# spec: MERISTEM-RUN-R001.7
@pytest.mark.parametrize(
    "request_limit,tool_limit,expected_calls", [(0, 10, 0), (1, 10, 1), (5, 2, 1)]
)
async def test_recursive_shared_budget_and_batch_refusal(
    request_limit, tool_limit, expected_calls
):
    calls = []

    async def model(messages, info):
        calls.append("call")
        return ModelResponse(
            parts=[
                program_support.call("sub_query", {"question": str(i)})
                for i in range(3)
            ]
        )

    result = await run_rlm(
        "root",
        config=config_of(
            own_plan(model=FunctionModel(model)),
            request_limit=request_limit,
            tool_calls_limit=tool_limit,
        ),
        ports=support.PORTS,
    )
    assert result["ok"] is False
    assert len(calls) == expected_calls


# spec: MERISTEM-RUN-R001.7
async def test_host_zero_request_limit_is_not_widened_to_fallback():

    support.register_run_decision_provider(
        lambda req: own_plan(
            model=FunctionModel(lambda *_: pytest.fail("must not dispatch")),
            budget=own_budget(request_limit=0),
        )
    )
    assert (await run_rlm("t", ports=support.PORTS))["ok"] is False


# spec: MERISTEM-RUN-R001.7
async def test_repeated_recursive_cancellation_waits_for_async_child_cleanup():
    import asyncio

    entered, cleaning, finish, cleaned = (asyncio.Event() for _ in range(4))

    async def root(messages, info):
        return ModelResponse(
            parts=[program_support.call("sub_query", {"question": "leaf"})]
        )

    async def child(messages, info):
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            cleaning.set()
            await finish.wait()
            cleaned.set()

    await program_support.ready_workers(support.PORTS, 1)
    parent = asyncio.create_task(
        run_rlm(
            "root",
            config=config_of(
                own_plan(model=FunctionModel(root)),
                sub_model=FunctionModel(child),
                max_concurrent_requests=1,
            ),
            ports=support.PORTS,
        )
    )
    try:
        await asyncio.wait_for(entered.wait(), 0.5)
        parent.cancel()
        await asyncio.wait_for(cleaning.wait(), 0.5)
        parent.cancel()
        assert not parent.done()
        finish.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(parent, 0.5)
        assert cleaned.is_set()
    finally:
        finish.set()
        if not parent.done():
            parent.cancel()
        await asyncio.gather(parent, return_exceptions=True)


# spec: MERISTEM-RUN-R001.7
@pytest.mark.parametrize("given", [{}, {"tool_calls_limit": 50}])
async def test_recursive_run_refuses_oversized_batch_before_child_fanout(
    given,
):
    children = 0

    async def root(messages, info):
        return ModelResponse(
            parts=[
                program_support.call("sub_query", {"question": "leaf"})
                for _ in range(51)
            ]
        )

    async def child(messages, info):
        nonlocal children
        children += 1
        return ModelResponse(parts=[TextPart("child")])

    result = await run_rlm(
        "root",
        config=config_of(
            own_plan(model=FunctionModel(root)),
            sub_model=FunctionModel(child),
            **given,
        ),
        ports=support.PORTS,
    )
    assert result["ok"] is False and children == 0
    assert "tool_calls_limit" in result["error"]


@pytest.mark.parametrize(
    "case",
    [
        "child",
        "current",
        "missing_lineage",
        "factory",
        "empty",
        "legacy",
        "empty_with_legacy",
        "provider_failure",
    ],
)
async def test_recursive_history_selection_refuses_before_model(case):
    import json

    calls = []
    selections = []
    legacy_calls = []

    def model(messages, info):
        calls.append(messages)
        return ModelResponse(parts=[TextPart("answer")])

    async def select(request):
        selections.append(request.run_id)
        if case == "provider_failure":
            raise PermissionError("private provider details")
        if case in {"empty", "empty_with_legacy"}:
            return host_ports.RunCheckpointSelection(request.run_id, None, None)
        return host_ports.RunCheckpointSelection(
            request.run_id,
            "checkpoint" if case == "current" else None,
            json.dumps(
                {
                    "version": 1,
                    "phase": "completed",
                    "child_id": "child",
                    "conversation_id": "conversation",
                    "predecessor_run_id": "prior",
                    "history_revision": "revision",
                    "messages": [
                        {"role": "user", "text": "earlier"},
                        {"role": "assistant", "text": "answer"},
                    ],
                }
            ),
            completed_child=host_ports.CompletedChildBinding(
                "child", "conversation", "prior", "revision"
            ),
        )

    async def legacy(request):
        legacy_calls.append(request.run_id)
        return "legacy history"

    if case == "factory":
        support.register_run_checkpoint_store(lambda *_: None)
    elif case == "legacy":
        support.register_run_history_provider(legacy)
    else:
        support.register_run_checkpoint_provider(select)
        if case == "empty_with_legacy":
            support.register_run_history_provider(legacy)
    lineage = (
        None if case == "missing_lineage" else LineageBinding("run", "root", "root")
    )
    result = await run_rlm(
        "task",
        config=config_of(own_plan(model=FunctionModel(model))),
        lineage=lineage,
        ports=support.PORTS,
    )
    if case in {"empty", "empty_with_legacy"}:
        assert result["ok"] is True
        assert len(calls) == 1 and selections == ["run"]
        assert legacy_calls == []
    else:
        assert result["ok"] is False
        assert calls == []
        assert selections == (
            ["run"] if case in {"child", "current", "provider_failure"} else []
        )
        assert legacy_calls == (["run"] if case == "legacy" else [])
        assert "private provider details" not in result["error"]


# spec: MERISTEM-HARNESS-CYCLE-R086.3
@pytest.mark.spec("MERISTEM-HARNESS-CYCLE-R086.3")
async def test_rlm_cancel_drains_through_cancelling_and_propagates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A host cancel moves the level through Cancelling to a drained stop.

    The level state follows the run machine, and the original cancellation
    is what propagates to the caller, not a wrapped failure.
    """
    calls: list[tuple[str, str, str]] = []
    original = rlm_runner.transition

    def spy(status, event, guard_facts=None):
        result = original(status, event, guard_facts)
        calls.append((status.value, event.value, result.value))
        return result

    monkeypatch.setattr(rlm_runner, "transition", spy)

    entered = asyncio.Event()

    async def hang(messages, info):
        entered.set()
        await asyncio.Event().wait()
        return ModelResponse(parts=[TextPart("done")])

    execution = asyncio.create_task(
        run_rlm(
            "cancel-task",
            config=config_of(own_plan(model=FunctionModel(hang))),
            ports=support.PORTS,
        )
    )
    try:
        await asyncio.wait_for(entered.wait(), 0.5)
        execution.cancel("host stop")
        with pytest.raises(asyncio.CancelledError):
            await execution
    finally:
        if not execution.done():
            execution.cancel()
            await asyncio.gather(execution, return_exceptions=True)
    assert calls == [
        ("running", "cancel", "cancelling"),
        ("cancelling", "drain_complete", "stopped_cancelled"),
    ]
