"""Task-graph fan-out: dependency-ordered parallel stages inside one received budget.

The run loop's fan-out entry (MERISTEM-RUN-R021) hands a received task graph
here; each finished node's result feeds ``submit_fanout_results`` and the
plan's output task ends at ``run_coordinator``. The module applies the graph
it receives and decides nothing: it holds no store, serves no operation and
selects no node, rung or winner. Every limit it enforces arrives as a received
value; the fan-out budget caps the nodes in flight, as ``RunBudget`` caps the
run's concurrent requests.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

TASK_GRAPH_CYCLE = "TASK_GRAPH_CYCLE"
TASK_GRAPH_DEPENDENCY_UNKNOWN = "TASK_GRAPH_DEPENDENCY_UNKNOWN"


class TaskGraphRefused(RuntimeError):
    """The graph was refused before any node ran; the run fails closed with its code."""

    def __init__(self, code: str) -> None:
        if type(code) is not str or not code.strip():
            raise ValueError("a task-graph refusal needs a closed code")
        self.code = code
        super().__init__(f"task_graph_refused: {code}")


@dataclass(frozen=True, slots=True)
class TaskNode:
    """One node of a fan-out; ``after`` names the nodes that finish before it."""

    node_id: str
    after: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class TaskGraph:
    """The nodes of one fan-out, in declaration order."""

    nodes: tuple[TaskNode, ...]

    def layers(self) -> tuple[tuple[str, ...], ...]:
        """Return the topological layering of the graph.

        Layer ``n`` holds every node whose prerequisites all sit in earlier
        layers, in declaration order inside each layer. An ``after`` name no
        node carries refuses ``TASK_GRAPH_DEPENDENCY_UNKNOWN``; prerequisites
        that never settle refuse ``TASK_GRAPH_CYCLE``. A self-dependency is a
        cycle. The call runs before any node starts.
        """
        index: dict[str, int] = {}
        for node in self.nodes:
            node_id = node.node_id
            if type(node_id) is not str or not node_id:
                raise ValueError("a task-graph node needs a non-empty node_id")
            if node_id in index:
                raise ValueError(f"duplicate task-graph node id: {node_id}")
            index[node_id] = len(index)
        for node in self.nodes:
            for dependency in node.after:
                if dependency not in index:
                    raise TaskGraphRefused(TASK_GRAPH_DEPENDENCY_UNKNOWN)
        placed: set[str] = set()
        layers: list[tuple[str, ...]] = []
        frontier = tuple(node.node_id for node in self.nodes if not node.after)
        while frontier:
            layers.append(frontier)
            placed.update(frontier)
            frontier = tuple(
                node.node_id
                for node in self.nodes
                if node.node_id not in placed
                and all(dependency in placed for dependency in node.after)
            )
        if len(placed) != len(self.nodes):
            raise TaskGraphRefused(TASK_GRAPH_CYCLE)
        return tuple(layers)


@dataclass(frozen=True, slots=True)
class TaskGraphRun:
    """One finished fan-out: every node result and the node trace.

    ``outputs`` maps each node id to the value its work returned, in
    declaration order. ``trace`` holds one ``task_node_started`` and one
    ``task_node_finished`` entry per node that ran to completion, in the order
    they happened; a node that failed keeps its start entry and no finish.
    """

    outputs: Mapping[str, Any]
    trace: tuple[Mapping[str, Any], ...]


async def run_task_graph(
    graph: TaskGraph,
    *,
    run_node: Callable[[str], Awaitable[Any]],
    fanout_budget: int,
) -> TaskGraphRun:
    """Run the graph in dependency order and return its results and trace.

    The graph is validated first: a cycle or an unknown dependency refuses
    ``TaskGraphRefused`` before any node runs. Each stage of the layering runs
    in parallel and a node starts as soon as the nodes it depends on finish;
    at most ``fanout_budget`` nodes run at once and waiting nodes hold no
    slot. ``run_node(node_id)`` runs one node and returns its result; a node
    that raises fails the run closed and its dependents stay unstarted.
    """
    if type(fanout_budget) is not int or fanout_budget < 1:
        raise ValueError("fanout_budget must be a positive integer")
    layers = graph.layers()
    rank = {
        node_id: position for position, layer in enumerate(layers) for node_id in layer
    }
    order = tuple(node_id for layer in layers for node_id in layer)
    dependents: dict[str, list[str]] = {node.node_id: [] for node in graph.nodes}
    for node in graph.nodes:
        for dependency in node.after:
            dependents[dependency].append(node.node_id)
    pending = {node.node_id: len(node.after) for node in graph.nodes}
    ready = list(layers[0]) if layers else []
    results: dict[str, Any] = {}
    trace: list[Mapping[str, Any]] = []
    in_flight: dict[asyncio.Task[Any], str] = {}

    async def worker(node_id: str) -> Any:
        trace.append({"type": "task_node_started", "node_id": node_id})
        result = await run_node(node_id)
        trace.append({"type": "task_node_finished", "node_id": node_id})
        return result

    try:
        while ready or in_flight:
            while ready and len(in_flight) < fanout_budget:
                node_id = ready.pop(0)
                in_flight[asyncio.create_task(worker(node_id))] = node_id
            done, _ = await asyncio.wait(in_flight, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                node_id = in_flight.pop(task)
                results[node_id] = task.result()
                for dependent in dependents[node_id]:
                    pending[dependent] -= 1
                    if pending[dependent] == 0:
                        ready.append(dependent)
            ready.sort(key=rank.__getitem__)
    except BaseException:
        for task in in_flight:
            task.cancel()
        if in_flight:
            await asyncio.gather(*in_flight, return_exceptions=True)
        raise
    outputs = {node_id: results[node_id] for node_id in order}
    return TaskGraphRun(outputs=outputs, trace=tuple(trace))


def check_schedule_order(graph: TaskGraph, trace: Sequence[Mapping[str, Any]]) -> bool:
    """Return true when no node starts before every node it depends on finished.

    This is the ordering property of MERISTEM-RUN-R021, checked on a recorded
    run trace. The engine's prover checks the same property as the proof
    obligation ``rl/task_graph_schedule_is_ordered`` beside the fan-out budget
    theorem of MERISTEM-RUN-R020.3.
    """
    after = {node.node_id: node.after for node in graph.nodes}
    finished: set[str] = set()
    for entry in trace:
        node_id = entry.get("node_id")
        if entry.get("type") == "task_node_finished":
            if type(node_id) is not str:
                return False
            finished.add(node_id)
        elif entry.get("type") == "task_node_started":
            if type(node_id) is not str or node_id not in after:
                return False
            if not set(after[node_id]) <= finished:
                return False
    return True


__all__ = [
    "TASK_GRAPH_CYCLE",
    "TASK_GRAPH_DEPENDENCY_UNKNOWN",
    "TaskGraph",
    "TaskGraphRefused",
    "TaskGraphRun",
    "TaskNode",
    "check_schedule_order",
    "run_task_graph",
]
