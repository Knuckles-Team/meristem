"""Bound tests for the task-graph fan-out of MERISTEM-RUN-R021."""

from __future__ import annotations

import asyncio

import pytest

from meristem.harness.task_graph import (
    TaskGraph,
    TaskGraphRefused,
    TaskNode,
    check_schedule_order,
    run_task_graph,
)

pytestmark = pytest.mark.spec("MERISTEM-RUN-R021")

_NODE_TRACE = ("task_node_started", "task_node_finished")


async def _reached(event: asyncio.Event) -> None:
    # A deadline makes broken scheduling fail instead of hanging; it never
    # decides or asserts relative ordering from elapsed wall-clock duration.
    await asyncio.wait_for(event.wait(), timeout=5)


def _traced_nodes(run_trace, node_ids):
    """Return one list of trace kinds per node, in trace order."""
    return [
        [entry["type"] for entry in run_trace if entry["node_id"] == node_id]
        for node_id in node_ids
    ]


async def test_independent_nodes_run_in_parallel():
    """Independent nodes run together, inside the received fan-out budget."""
    graph = TaskGraph((TaskNode("first"), TaskNode("second"), TaskNode("third")))
    release_second = asyncio.Event()
    timeline: list[tuple[str, str]] = []
    active = 0
    peak = 0

    async def run_node(node_id: str) -> str:
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        timeline.append((node_id, "start"))
        if node_id == "first":
            # "first" stays in flight until its parallel peer "second" runs.
            await release_second.wait()
        if node_id == "second":
            release_second.set()
        active -= 1
        timeline.append((node_id, "finish"))
        return f"result:{node_id}"

    run = await run_task_graph(graph, run_node=run_node, fanout_budget=2)

    # Two nodes were in flight at once and never more than the budget.
    assert peak == 2
    assert list(run.outputs) == ["first", "second", "third"]
    assert run.outputs == {
        "first": "result:first",
        "second": "result:second",
        "third": "result:third",
    }
    # "second" started while "first" was still in flight: real overlap.
    assert timeline.index(("second", "start")) < timeline.index(("first", "finish"))
    assert _traced_nodes(run.trace, ("first", "second", "third")) == [
        list(_NODE_TRACE),
        list(_NODE_TRACE),
        list(_NODE_TRACE),
    ]
    assert check_schedule_order(graph, run.trace) is True


async def test_node_waits_for_its_dependencies():
    """A node starts only after every node it depends on has finished."""
    graph = TaskGraph(
        (
            TaskNode("left"),
            TaskNode("right"),
            TaskNode("join", ("left", "right")),
        )
    )
    left_started = asyncio.Event()
    right_started = asyncio.Event()
    release_left = asyncio.Event()
    release_right = asyncio.Event()
    timeline: list[tuple[str, str]] = []

    async def run_node(node_id: str) -> str:
        timeline.append((node_id, "start"))
        if node_id == "left":
            left_started.set()
            await release_left.wait()
        if node_id == "right":
            right_started.set()
            await release_right.wait()
        timeline.append((node_id, "finish"))
        return f"result:{node_id}"

    parent = asyncio.create_task(
        run_task_graph(graph, run_node=run_node, fanout_budget=3)
    )
    await _reached(left_started)
    await _reached(right_started)
    # Both prerequisites are in flight: the dependant has not started.
    assert ("join", "start") not in timeline
    release_left.set()
    release_right.set()
    run = await parent

    assert timeline.index(("join", "start")) > timeline.index(("left", "finish"))
    assert timeline.index(("join", "start")) > timeline.index(("right", "finish"))
    assert list(run.outputs) == ["left", "right", "join"]
    assert _traced_nodes(run.trace, ("left", "right", "join")) == [
        list(_NODE_TRACE),
        list(_NODE_TRACE),
        list(_NODE_TRACE),
    ]
    assert check_schedule_order(graph, run.trace) is True


async def test_cycle_refused_before_any_node_runs():
    """A cyclic graph refuses before any node runs, as does an unknown dependency."""
    started: list[str] = []

    async def run_node(node_id: str) -> str:
        started.append(node_id)
        return f"result:{node_id}"

    cyclic = TaskGraph((TaskNode("alpha", ("beta",)), TaskNode("beta", ("alpha",))))
    with pytest.raises(TaskGraphRefused) as refused:
        await run_task_graph(cyclic, run_node=run_node, fanout_budget=2)
    assert refused.value.code == "TASK_GRAPH_CYCLE"
    assert started == []

    dangling = TaskGraph((TaskNode("alpha", ("missing",)),))
    with pytest.raises(TaskGraphRefused) as refused:
        await run_task_graph(dangling, run_node=run_node, fanout_budget=2)
    assert refused.value.code == "TASK_GRAPH_DEPENDENCY_UNKNOWN"
    assert started == []
