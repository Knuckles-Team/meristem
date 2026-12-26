# MERISTEM-RUN — Data model

The records below are the types the run rows add. The row that defines each type is in `requirements.md`.

## Process control steps

- `RunTask.branch`, `RunTask.join`, `RunTask.decision` and `RunTask.approval` in `meristem/graph/state.py` (`MERISTEM-RUN-R018.1`): optional mappings that mirror the engine control steps. A task carries at most one, and never with a tool call. Unknown keys refuse at validation.
- `DecisionVerdict` in `meristem/host_ports.py` (`MERISTEM-RUN-R018.1`): `record_id`, `taken_task_ids`, `outputs` and `abstention`. The engine code of an abstention fails the step.
- `ApprovalOutcome` in the same file (`MERISTEM-RUN-R018.1`): `verdict` (`approve`, `reject` or `timeout`), `approver` and `decided_at_ms`.
- `DecisionPort` and `ApprovalWaiter` in the same file (`MERISTEM-RUN-R018.1`): the async callables the host binds through `HostPorts.decision` and `HostPorts.approval`.
- `DecisionPortUnavailable`, `ApprovalWaiterUnavailable`, `BranchVerdictInvalid`, `ApprovalRejected`, `ApprovalTimedOut` and `DecisionAbstained` in `meristem/graph/state.py` (`MERISTEM-RUN-R018.1` to `MERISTEM-RUN-R018.5`): the refusal classes of the control steps.

## Agent steps

- `RunTask.agent`, `RunTask.start_rank` and `RunTask.starts_after` in `meristem/graph/state.py` (`MERISTEM-RUN-R034`): the pinned agent of a step, its place among ready steps, and whether it needs a result of its dependencies or only their end.
- `AgentPin`, `AgentStep`, `StepOutput`, `AgentStepResult` and `AgentStepRunner` in `meristem/host_ports.py` (`MERISTEM-RUN-R034`): what the harness hands to the host for one step, and how its agent ended. The host binds the runner through `HostPorts.agent_steps`.
- `StepGate` in the same file (`MERISTEM-RUN-R034.1`): the async callable that holds a paused run before its next step. The host binds it through `HostPorts.step_gate`.
- `_Snapshot.step_ends` in `meristem/graph/checkpoint.py` (`MERISTEM-RUN-R034`): the child, the reason and the use of each ended agent step, and the reason of each step skipped after one.

## Durable orchestration

- `RetryPolicy` in `meristem/graph/state.py` (`MERISTEM-RUN-R023`): `max_attempts`, `backoff_ms`, `backoff_factor`, `jitter_ms` and `retry_on`, received per task; `_Snapshot.task_attempts` counts attempts started.
- `ResumeValue` in `meristem/graph/state.py` and `RunTask.interrupt` (`MERISTEM-RUN-R024`): the resume input (`interrupt_id`, `outcome`, `value`, `resumed_by`) and the interrupt task fields; `RunStatus.SUSPENDED`, the checkpoint phase `suspended`, `_Snapshot.suspend_count` and `_Snapshot.pending_interrupt`.
- `CheckpointRevision` and `ForkSpec` in `meristem/host_ports.py` and `meristem/graph/state.py` (`MERISTEM-RUN-R025`): one retained revision's metadata and the fork request (`source_run_id`, `revision`, `state_patch`).
- `RunTask.map` and `_Snapshot.map_sizes` (`MERISTEM-RUN-R026`): the map task fields and the stored element counts; children are keyed `<task_id>[<index>]`.
- `EffectJournalPort` and `EffectRecord` in `meristem/host_ports.py` (`MERISTEM-RUN-R027`): the begin and resolve calls and the engine's effect record.
- The delta content shape keyed `delta` (`MERISTEM-RUN-R001.8.1`): `base_revision`, the scalar fields and the changed task slots.
## Computer-use records

- `RunTask.computer_use` in `meristem/graph/state.py` (`MERISTEM-RUN-R022.9`): optional mapping with `goal`, `allowed_ops`, `max_steps`, `target_class` (`disposable`, `attended` or `unattended`) and `session_id` (required for the last two classes, refused for the first). A task carries it alone, never with a tool call or another control field; unknown keys refuse at validation.
- `ComputerUseConfig` in the same file (`MERISTEM-RUN-R022.1`, `MERISTEM-RUN-R022.6`, `MERISTEM-RUN-R022.7`): the received settings `excerpt_bytes` (default 4096, at most 65536), `page_bytes` (default 32768, at most 1048576), `max_parallel_steps` (default 1, at most 64), `observe_budget_ms` (default 300), `decide_budget_ms` (default 12100), `act_budget_ms` (default 105) and `verify_budget_ms` (default 10). Every value is a positive integer; `HarnessConfig.computer_use` carries it.
- The phase-duration fields of the step record and the ordered phase-sample list (`MERISTEM-RUN-R022.1`): four elapsed-millisecond fields (observe, decide, act, verify) per step record and at most 128 ordered samples in the terminal result.
- The state-id field on the action and observation envelopes in `meristem/runtime/events.py` (`MERISTEM-RUN-R022.3`): the driver issues it on every observation and the loop stamps it on the next action.
- `ComputerUseTaskResult` in `meristem/harness/computer_use_loop.py` (`MERISTEM-RUN-R022.5`, planned): `verdict` and `evidence` only; no success field exists on it.
- `TargetSandboxLifecycle` in `meristem/runtime/computer_use_tier.py` (`MERISTEM-RUN-R022.8`, planned): the async protocol `create`, `snapshot`, `reset` and `destroy` the host binds through `HostPorts.target_sandbox`.
- `GOAL_CHECK_INCOMPLETE` in `meristem/graph/state.py` (`MERISTEM-RUN-R022.5`, planned) and `COMPUTER_USE_DRIVER_UNAVAILABLE`, `COMPUTER_USE_SANDBOX_UNAVAILABLE` in the same file (`MERISTEM-RUN-R022.9`, planned): the refusal classes of the computer-use rows.

## State machine: target-sandbox

| From | Event | To |
|---|---|---|
| absent | create | created |
| created | snapshot | snapshotted |
| snapshotted | snapshot | snapshotted |
| snapshotted | reset | snapshotted |
| created | destroy | destroyed |
| snapshotted | destroy | destroyed |

- Initial: absent.
- Terminal: destroyed.
- Refusal: SANDBOX_LIFECYCLE_INVALID on every event the table does not declare.
- Illegal pairs: (absent, snapshot), (absent, reset), (absent, destroy), (created, reset), (destroyed, create), (destroyed, snapshot), (destroyed, reset), (destroyed, destroy).
