# Eval harness seam contract

Provider: medulla MEDULLA-DECISION-ENGINE-R904
Provider: medulla MEDULLA-DECISION-ENGINE-R904.1
Provider: medulla MEDULLA-LEAN-JUSTIFICATION-R008
Provider: scion-sdk SCION-CENTRALIZED-CAPABILITIES-R061.1
Consumer: meristem MERISTEM-RUN-R021
Consumer: meristem MERISTEM-RUN-R021.1
Consumer: meristem MERISTEM-RUN-R021.2

## Wire shape

Medulla owns the eval facts: dataset curation and reads (R904.1), per-sample facts (R904.2),
disagreement and agreement records (R904.3), cost (R904.4), drift (R904.5). Meristem never stores
an eval fact: the harness reads dataset cases through the engine's served operations (via the host
port set the arbora host binds) and emits `eval_step_graded` and `eval_case_graded` events to the
host event sink; the engine stores what the events name. The trajectory verdict is never computed in
meristem: `MERISTEM-RUN-R021.1` sends the recorded step digests to the engine's trajectory oracle
(`MEDULLA-LEAN-JUSTIFICATION-R008`), which answers a per-step verdict over its host port.

The fault transport is the SDK's: `MERISTEM-RUN-R021.2` binds the fault-injecting
`ToolCaller` of `SCION-CENTRALIZED-CAPABILITIES-R061.1` through `HostPorts.tool_caller`
(`meristem/host_ports.py`), applies the case's received fault script through that port only, and
reads the recorded call log from the SDK's recorded-call shape. Meristem holds no second transport
and no fault script.

## Refusal codes

Medulla refuses with its own typed codes and the engine reports them: `EVAL_DATASET_*` family codes
of the R904 rows for a dataset read that fails, `EVAL_MODEL_MISSING` and `PROVER_UNAVAILABLE` from
the trajectory oracle port. Meristem reports these through the run's existing refusal channel
without a fallback. The SDK refuses with the transport codes of R061.1; meristem reports them as
`ToolCallRefused`/`ToolCallFailed` through the existing tool-step path. Meristem's own codes are
`EVAL_CASE_UNAVAILABLE`, `TRAJECTORY_ORACLE_UNAVAILABLE`, `FAULT_SCRIPT_UNAVAILABLE`,
`SCRIPT_UNAVAILABLE`, `ADVERSARIAL_CASE_UNAVAILABLE`, `SANDBOX_UNAVAILABLE` and `EVAL_MODE_UNAVAILABLE`,
each raised before any model call when its input is absent.

## Authoritative types

Dataset case, sample fact, disagreement record, cost fact and drift fact are medulla types reached
through the generated client; meristem parses them as received values and never re-shapes them.
The trajectory verdict is the engine's type; meristem forwards it into the grade event. The fault
script and the recorded call log are SDK types. The event payloads `eval_step_graded` and
`eval_case_graded` carry digests and verdict codes only — never prompt text, never tool output
bodies.

## Test vectors

- `MEDULLA-DECISION-ENGINE-R904.1` <-> `MERISTEM-RUN-R021.1`: a committed fixture case (input,
  expected outputs, bounds) reads through the generated client and drives one replay run;
  `tests/test_eval_harness.py::test_a_recorded_trajectory_fails_at_its_first_illegal_transition`
  (planned).
- `MEDULLA-LEAN-JUSTIFICATION-R008` <-> `MERISTEM-RUN-R021.1`: a stub oracle port answering
  `fail` at step index 2 fails the case at that step even when the final answer matches.
- `SCION-CENTRALIZED-CAPABILITIES-R061.1` <-> `MERISTEM-RUN-R021.2`: a fixture fault script
  (timeout at call 2, schema-invalid at call 3) grades the recovery and records the call log;
  `tests/test_eval_harness.py::test_an_injected_timeout_is_graded_against_the_received_recovery`
  (planned).
