# MERISTEM-SCM — Research

## Grounding

- Entry: `meristem/harness/changeset_loop.py:284` (`run_changeset_cycle`) runs one edit, gate and submit cycle.
- Symbol edits: `meristem/harness/changeset_loop.py:154` (`run_symbol_edit`) applies one symbol change against a read snapshot.
- Edit parsing: `meristem/harness/edit_engine.py:171` (`parse_edits`) turns model text into `Edit` values.
- Host seam: `meristem/host_ports.py:719` (`engine_decision` field) and `meristem/host_ports.py:746` (`engine_decision_port`) hold the received engine decision port.
- Delivery run: `meristem/harness/delivery_run.py:73` (`deliver_inputs`), `:93` (`revise_proposal`), `:139` (`dispose_thread`), `:193` (`report`), `:220` (`reconcile`) and `:254` (`drain_background`).
- Owner rows: `MEDULLA-SCM-R002`, `MEDULLA-SCM-R003`, `ARBORA-OPS-R848` and `ARBORA-OPS-R849` own the changeset store, the head read, the workspace and the server gates.
- Contracts: `contracts/changeset-acceptance.md:1`, `contracts/delivery-assignment.md:1`, `contracts/run-operations.md:1` and `contracts/task-dispatch.md:1` hold the seam shapes.
- Store: none; `meristem/harness/changeset_loop.py:85` (`CycleResult`) is the only run output.

## Assumptions

- A-1: The host binds a submitter and a gate runner before the loop starts. Status: resolved-by-fact `meristem/harness/changeset_loop.py:50`. Decision: the loop reads both as protocols and builds neither.
- A-2: A local sandbox backend proves control flow only. Status: decided D-1. Decision: the server gate on the changeset tree stays the landing authority, as `ARBORA-OPS-R849` states.
- A-3: Refusal codes of the delivery run are lowercase strings. Status: decided D-2. Decision: rows name them in the Outcome and use `Refuses: none.`.
- A-4: The engine returns the pre-plan refusals and the harness passes them through. Status: resolved-by-fact `meristem/host_ports.py:441`. Decision: no PREPLAN code is raised in meristem.

## Gap sweep

- crud: MERISTEM-SCM-R001
- consumers: MERISTEM-SCM-R010
- config: MERISTEM-SCM-R008
- docs: n/a: the rows and the four contracts are the documentation
- observability: MERISTEM-SCM-R012.6
- security-privacy: MERISTEM-SCM-R011.1
- performance: n/a: one cycle per call, bounded by the received budget
- deploy: n/a: the loop ships inside the meristem package with no separate unit
- non-goals: n/a: this spec does not store changesets, run server gates or pick tasks

## Contradictions

- same-repo: C-1
- cross-repo-index: none found; every cited `MEDULLA-` and `ARBORA-OPS-` row exists in the index
- constitution: none found against R-I; the loop applies received decisions and stores nothing
- ecosystem-boundaries: none found; medulla owns changeset facts and arbora owns the hosted operations
- C-1: Several rows named functions that the code does not have, for example `register_engine_decision_port` and `run_delivery_assignment`. Resolution: resolved `meristem/host_ports.py:746` and `meristem/harness/delivery_run.py:73`; the rows now name `HostPorts.engine_decision_port` and the six `delivery_run.py` functions.
- C-2: No module of this repo calls the six `delivery_run.py` functions, so the requirement of one assignment run is built only as host-composed parts. Resolution: decided D-4.

## Decisions

- D-1: The server gate lands a changeset. The local gate only proves the loop.
- D-2: Lowercase delivery codes appear in the Outcome and in the failure-mode cells. The gate takes only upper-snake codes in `Refuses:`.
- D-3: The code is the truth for names. The rows now cite the functions that exist.
- D-4: The rows R012.2 to R012.7 keep the requirement of one assignment run. The host composes the parts today, and the in-repo entry that runs them in sequence stays required.

## Alternatives

- A loop-owned changeset store. Rejected: medulla owns facts and records, and the harness keeps no store.
- A local gate that replaces the server gate. Rejected: `ARBORA-OPS-R849` requires the server gate on the changeset tree.
- Upper-casing the delivery codes. Rejected: it would invent codes that the code does not raise.

## Review

- Author: spec-readiness author agent MER-A
- Reviewer: independent review lane (spec-review), 2026-12-11
- Hand-checked rows: MERISTEM-SCM-R001, MERISTEM-SCM-R002, MERISTEM-SCM-R003.1, MERISTEM-SCM-R004.1, MERISTEM-SCM-R005.1, MERISTEM-SCM-R006.1, MERISTEM-SCM-R007.1, MERISTEM-SCM-R008, MERISTEM-SCM-R010, MERISTEM-SCM-R011.1, MERISTEM-SCM-R011.2, MERISTEM-SCM-R011.3, MERISTEM-SCM-R011.4, MERISTEM-SCM-R012.1, MERISTEM-SCM-R012.2, MERISTEM-SCM-R012.3, MERISTEM-SCM-R012.4, MERISTEM-SCM-R012.5, MERISTEM-SCM-R012.6, MERISTEM-SCM-R012.7
- R-1: R008 named `register_engine_decision_port`, which does not exist; the host binds `HostPorts.engine_decision`. Closed by: MERISTEM-SCM-R008
- R-2: R012.2 to R012.7 named `run_delivery_assignment` and private helpers that do not exist; the code has `deliver_inputs`, `revise_proposal`, `dispose_thread`, `report`, `reconcile` and `drain_background`. Closed by: MERISTEM-SCM-R012.2
- R-3: Rows R003.1 to R011.3 marked built modules as new, absent or without a caller. Closed by: MERISTEM-SCM-R010
- R-4: R001 and R002 bound tests that do not exist, and two test-spec lines marked built tests as planned. Closed by: MERISTEM-SCM-R001
- R-5: R012.5 omitted the refusals `delivery_report_not_ready` and `delivery_report_prerequisite_missing` that the code raises. Closed by: MERISTEM-SCM-R012.5
- R-6: R004.1, R005.1 and R007.1 omitted local refusals and skips the code applies (`round_tasks_missing`, `regression_command_missing`, empty artifact list). Closed by: MERISTEM-SCM-R005.1
- R-7: R011.2 Shape gave a shorter signature than `run_task_run` has; R010 omitted the `run_task` tool and the `task_run` field. Closed by: MERISTEM-SCM-R011.2
- R-8: The fixture files named by R003.1 to R007.1 do not exist, and `Refuses` cannot hold lowercase codes. Closed by: decided D-2
- R-9: The delivery rows have no in-repo caller of the six functions. Closed by: decided D-4

- Independent review (independent review lane (spec-review), 2026-12-11): mechanically verified all 30 rows against the code at the branch tip — every cited `file:line`, `file::symbol` and bound-test path resolves and each computed delivery_state is plausible — and deep-checked 6 of them semantically (Trigger/Outcome/Refuses vs implementation; bound tests assert the outcome, not just imports).
- No untrue row found: the semantic deep-check and the mechanical pass over every row agree with the code; the readiness lane's closures stand.
