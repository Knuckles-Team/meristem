# Arbora seam contract

Provider: arbora ARBORA-HOST-R007
Consumer: meristem MERISTEM-RUN-R001
Consumer: meristem MERISTEM-RUN-R019
Provider: arbora ARBORA-A2A-R028
Consumer: meristem MERISTEM-RUN-R027
Provider: arbora ARBORA-A2A-R029
Consumer: meristem MERISTEM-RUN-R025
Provider: arbora ARBORA-A2A-R030
Consumer: meristem MERISTEM-RUN-R024

## Decisions

| Capability | Owner | Decision |
|---|---|---|
| Public REST, MCP and A2A serving, gateway, multiplexer | arbora | Served only by arbora. Meristem hosts no server, A2A or ACP endpoint. |
| Deployment, installation, environment diagnostics, skill certification and the certification identity authority | arbora | Owned by arbora. Meristem has no `deployment/` package. |
| Fleet reconciliation, autoscaling, scaling authority and deploy watch | arbora | Owned by arbora. Meristem has no orchestration package. |
| Messaging adapters, request identity, readiness | arbora | Owned by arbora. |
| Process configuration | split | Connector base settings belong to the connector SDK. Meristem keeps no settings module: its only environment reads are the directory roots in `meristem/core/paths.py`, and `MERISTEM-RUN-R014` gates the package against duplicate environment readers. |
| Run execution | meristem | Meristem runs the loop. Arbora admits the run and passes the plan through host ports. |
| Named run plans | medulla, through arbora | A named plan is a choice: arbora's `decide_run` asks medulla's decision engine and returns the `RunPlan`; meristem applies it and holds no plan catalog (`MERISTEM-RUN-R019`). |

## Allowed call direction

Arbora calls meristem only through `meristem.api` and the public host module set. Meristem never imports arbora; it receives each decision and checkpoint through the host ports bound for the run.

## Wire shape

No served record crosses this seam. Arbora calls meristem in process and binds the host ports below; meristem never imports arbora.

| Direction | Call | Where |
|---|---|---|
| arbora to meristem | `AgentRunExecutor.execute_agent`, `iterate_run`, `iterate_client_run`, `run_rlm`, `execute_task_plan` entry points | `meristem/graph/executor.py`, `meristem/graph/hosted_run.py`, `meristem/rlm/runner.py`; called from `arbora/agent_runs.py`, `arbora/api/ops/plans.py`, `arbora/acp/adapter.py`, `arbora/api/contracts/agent_control_plane.py`, `arbora/a2a/anonymous_send.py` |
| arbora binds | `HostPorts.decide`, `HostPorts.models`, `HostPorts.events`, `HostPorts.scaffold_publication`, `HostPorts.run_history`, `HostPorts.caller`, `HostPorts.agent_steps`, `HostPorts.step_gate`, `HostPorts.checkpoint_store`, `HostPorts.active_child_input`, `HostPorts.durable_run_events` | `meristem/host_ports.py`; arbora binds the first four in `bind_run_ports` (`arbora/agent_runs.py`) and the history reader in `arbora/acp/local_runtime.py` |

The run plan is the one value that crosses: the decision provider returns a `RunPlan` (`model`, `steps`, `tool_names`, `toolsets`, `budget`, `stop`, `harness`, `client_transport`, `dependency_plan`, `initial_usage`, `render_receipt`), and `iterate_run` yields event dicts whose last event carries a `RunResult`.

## Refusal codes

Meristem refuses with typed exceptions and never substitutes a local default for an unbound or invalid host reply:

- `RunPlanUnavailable`: no model in the plan.
- `TypeError("the run decision provider must return a RunPlan")`: the provider returned another type.
- `ToolCallerUnavailable`: a tool step with no bound `ToolCaller`; raised before any task starts.
- `AgentStepsUnavailable` (`AGENT_STEPS_UNAVAILABLE`): an agent step with no bound `HostPorts.agent_steps`; raised before any task starts.
- `AgentStepFailed` (`AGENT_STEP_FAILED`): the output of the plan needs an agent step that ended without a result; the text names the task and the reason of the host.
- `CheckpointUnavailable`: the bound checkpoint port is unusable.
- `RenderReceiptRefused` with `receipt_invalid`, `receipt_stale`, `receipt_substituted`, `receipt_wrong_scope`, `consumer_undefined` or `revisions_unavailable`.
- `ClientCapabilityRefused`: the bound client transport denied a call.
- `RuntimeError("run checkpoint provider failed")`: a malformed or foreign history selection.

## Authoritative types

- Meristem: `meristem/host_ports.py` (port protocols and `register_*` functions), `meristem/graph/state.py` (`RunPlan`, `RunRequest`, `RunResult`, `RunBudget`, `StopRule`, `HarnessConfig`), `meristem/graph/render_receipt.py`.
- Arbora: `arbora/agent_runs.py` (`AgentRunPort`, `bind_run_ports`, `decide_run`).

## Test vectors

- `tests/test_host_ports.py`, `tests/test_run_loop.py` and `tests/test_hosted_run.py` hold the meristem-side vectors with a recorded host.
- `tests/test_named_run_plan.py` holds the named-plan vectors: the host's plan applied, and a named plan without a provider refused.
- `tests/gates/test_boundary_removal_census.py` holds the absence checks for the capabilities arbora owns.
- The arbora side proves the binding in its own host-composition tests.

## Durable orchestration seams

| Harness row | Arbora row | What crosses |
|---|---|---|
| `MERISTEM-RUN-R027` | `ARBORA-A2A-R028` | Arbora binds `HostPorts.effect_journal` over the engine effect receipt methods in its engine checkpoint binding and serves the revision list and read operations; it coalesces `resolve` into the next checkpoint publish. |
| `MERISTEM-RUN-R025` | `ARBORA-A2A-R029` | The served `runs.fork` builds `RunRequest.fork` (`source_run_id`, `revision`, optional `state_patch`) after its own preview, approval and scope checks and calls `iterate_run`. |
| `MERISTEM-RUN-R024` | `ARBORA-A2A-R030` | On the `interrupt` event and the `SUSPENDED` result the host persists the interrupt, releases the run lease and starts no loop; the served `runs.resume` verifies the resumer, then calls `iterate_run` with `RunRequest.resume` carrying `ResumeValue`. |

Refusal codes added to the harness side: `RETRY_POLICY_INVALID`, `RETRY_NOT_ALLOWED`, `RETRY_WAIT_UNAVAILABLE`, `RETRY_STATE_ILLEGAL`, `INTERRUPT_STATE_ILLEGAL`, `INTERRUPT_VALUE_INVALID`, `INTERRUPT_NOT_SUSPENDED`, `INTERRUPT_STALE`, `INTERRUPT_PAYLOAD_TOO_LARGE`, `INTERRUPT_SCHEMA_INVALID`, `FORK_REVISION_UNKNOWN`, `FORK_PATCH_INVALID`, `MAP_FANOUT_EXCEEDED`, `MAP_INPUT_NOT_ARRAY`, `MAP_SPEC_INVALID`, `MAP_STATE_ILLEGAL`, `EFFECT_JOURNAL_UNAVAILABLE`, `EFFECT_KEY_CONFLICT`, `CHECKPOINT_DELTA_BASE_STALE` and `CHECKPOINT_DELTA_INVALID`; the host maps each to its served error.

`ResumeValue` fields: `interrupt_id` (sha256 hex), `outcome` (`resumed`, `cancelled` or `timed_out`), `value` (JSON) and `resumed_by` (the verified principal). Test vectors: `tests/test_interrupt_node.py` and `tests/test_checkpoint_fork.py` run them with a recorded host.

## Implementing specs

| Side | Spec IDs |
|---|---|
| Provider | ARBORA-HOST-R007, ARBORA-HOST-R011, ARBORA-HOST-R027.1, ARBORA-A2A-R028, ARBORA-A2A-R029, ARBORA-A2A-R030 |
| Consumer | MERISTEM-RUN-R001, MERISTEM-RUN-R008, MERISTEM-RUN-R014, MERISTEM-RUN-R016, MERISTEM-RUN-R019, MERISTEM-RUN-R024, MERISTEM-RUN-R025, MERISTEM-RUN-R027, MERISTEM-RUN-R034, MERISTEM-RUN-R034.1 |
