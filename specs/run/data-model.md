# MERISTEM-RUN — Data model

The records below are the types the run rows add. The row that defines each type is in `requirements.md`.

## Process control steps

- `RunTask.branch`, `RunTask.join`, `RunTask.decision` and `RunTask.approval` in `meristem/graph/state.py` (`MERISTEM-RUN-R018.1`): optional mappings that mirror the engine control steps. A task carries at most one, and never with a tool call. Unknown keys refuse at validation.
- `DecisionVerdict` in `meristem/host_ports.py` (`MERISTEM-RUN-R018.1`): `record_id`, `taken_task_ids`, `outputs` and `abstention`. The engine code of an abstention fails the step.
- `ApprovalOutcome` in the same file (`MERISTEM-RUN-R018.1`): `verdict` (`approve`, `reject` or `timeout`), `approver` and `decided_at_ms`.
- `DecisionPort` and `ApprovalWaiter` in the same file (`MERISTEM-RUN-R018.1`): the async callables the host binds through `HostPorts.decision` and `HostPorts.approval`.
- `DecisionPortUnavailable`, `ApprovalWaiterUnavailable`, `BranchVerdictInvalid`, `ApprovalRejected`, `ApprovalTimedOut` and `DecisionAbstained` in `meristem/graph/state.py` (`MERISTEM-RUN-R018.1` to `MERISTEM-RUN-R018.5`): the refusal classes of the control steps.

## Durable orchestration

- `RetryPolicy` in `meristem/graph/state.py` (`MERISTEM-RUN-R023`): `max_attempts`, `backoff_ms`, `backoff_factor`, `jitter_ms` and `retry_on`, received per task; `_Snapshot.task_attempts` counts attempts started.
- `ResumeValue` in `meristem/graph/state.py` and `RunTask.interrupt` (`MERISTEM-RUN-R024`): the resume input (`interrupt_id`, `outcome`, `value`, `resumed_by`) and the interrupt task fields; `RunStatus.SUSPENDED`, the checkpoint phase `suspended`, `_Snapshot.suspend_count` and `_Snapshot.pending_interrupt`.
- `CheckpointRevision` and `ForkSpec` in `meristem/host_ports.py` and `meristem/graph/state.py` (`MERISTEM-RUN-R025`): one retained revision's metadata and the fork request (`source_run_id`, `revision`, `state_patch`).
- `RunTask.map` and `_Snapshot.map_sizes` (`MERISTEM-RUN-R026`): the map task fields and the stored element counts; children are keyed `<task_id>[<index>]`.
- `EffectJournalPort` and `EffectRecord` in `meristem/host_ports.py` (`MERISTEM-RUN-R027`): the begin and resolve calls and the engine's effect record.
- The delta content shape keyed `delta` (`MERISTEM-RUN-R001.8.1`): `base_revision`, the scalar fields and the changed task slots.
