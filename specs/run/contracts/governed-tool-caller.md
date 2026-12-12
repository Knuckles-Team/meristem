# Governed tool caller seam contract

Provider: arbora ARBORA-RELEASE-R003.4.9
Consumer: meristem MERISTEM-RUN-R001.6.6

## Wire shape

No served record crosses this seam. The governed `ToolCaller` travels in process: arbora's registered operation `agents.plan_run` (`arbora/api/ops/plans.py::handle_plan_run`) builds the governed caller over the served invoke pipeline and binds it into the harness port set before the run entry point. Meristem's scheduler takes the caller from `HostPorts.tool_caller` (`meristem/host_ports.py:734`); each ready tool step resolves its bindings (`resolve_tool_bindings`, `meristem/graph/dependency.py:605`), calls `tool_caller(server, tool, arguments, task_id)` once and records the result through `_tool_result` (`meristem/graph/dependency.py:701`). Meristem never builds a caller of its own and makes no direct gateway call.

## Refusal codes

- Arbora refuses with `UNAVAILABLE` when no invoke pipeline is bound.
- Meristem refuses with `ToolCallerUnavailable` (`meristem/graph/state.py:363`): a tool step with no bound `ToolCaller`, raised before any task starts. Cancelling the run cancels an in-flight caller task.

## Authoritative types

- Arbora: `arbora/api/ops/plans.py` (`FleetStepTools`, `LateStepInvoke`, `execute_task_plan`).
- Meristem: the `ToolCaller` protocol and `HostPorts.tool_caller` in `meristem/host_ports.py`; `ToolStepResult` and `ToolCallerUnavailable` in `meristem/graph/state.py`; the per-task tool branch in `meristem/graph/dependency.py`.

## Test vectors

- Meristem: `tests/test_dependency.py::test_execute_graph_routes_tool_steps_through_the_bound_caller` enters the public run API and observes the caller invoked once per tool step; `tests/test_dependency.py::test_cancel_cancels_inflight_tool_call` observes the cancellation of an in-flight call.
- Arbora: `tests/api/test_plan_run_ops.py::test_handle_plan_run_binds_the_governed_caller` observes the caller bound to the pipeline (L3).
