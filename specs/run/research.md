# MERISTEM-RUN — Research

## Grounding

- Entry: `meristem/graph/executor.py:259` (`iterate_run`) runs one agent run from a received plan.
- Executor class: `meristem/graph/executor.py:870` (`AgentRunExecutor`) is the host-facing run entry.
- Graph entry: `meristem/graph/runner.py:103` (`execute_graph`) wraps the run for arbora.
- Fallback plan: `meristem/graph/state.py:743` (`default_run_plan`) builds a plan without a host decision port.
- Media: `meristem/graph/media.py:97` (`reserve_images`) reserves the image token cost before the first model request.
- Attachments: `meristem/graph/executor.py:222` (`_attachment_input`) enforces the received input grant.
- Workspace: `meristem/runtime/workspace.py:130` (`DevWorkspace`) holds `apply_projection` for the projection rows.
- Workflows: `meristem/harness/plan.py:377` (`resolve_workflows`) reads the received workflow registry.
- Replay: `meristem/harness/replay_intake.py:29` (`admit_replay_events`) admits replayed events.
- Retrieval: `meristem/harness/retrieval_step.py:76` (`run_retrieval_round`) and `:112` (`read_discover_verdict`) apply the retrieval verdicts.
- Host seams: `contracts/arbora.md:1`, `contracts/medulla.md:1`, `contracts/scion-sdk.md:1` and `contracts/repository-manager.md:1` hold the shapes the run consumes.
- Retired ID aliases: `.config/spec-aliases.toml:5` maps the former `MERISTEM-BOUNDARY-` and `AU-BOUNDARY-` rows onto `MERISTEM-RUN-` rows.
- Store: none; `meristem/graph/state.py:743` reads only the request and the bundle configuration.

## Assumptions

- A-1: The host binds every port the run needs and the run reads them through `HostPorts`. Status: resolved-by-fact `meristem/host_ports.py:719`. Decision: the run builds no port of its own.
- A-2: Lowercase refusal strings and exception classes are the run refusals. Status: decided D-1. Decision: rows name them in the Outcome and use `Refuses: none.` unless an upper-snake code exists.
- A-3: Several rows state "no caller exists yet" for code that now exists. Status: decided D-2. Decision: the code is the truth and the author report lists each row.
- A-4: The retired boundary row IDs stay resolvable through the alias file. Status: resolved-by-fact `.config/spec-aliases.toml:5`. Decision: no row is re-created under a retired ID.

## Gap sweep

- crud: MERISTEM-RUN-R001.1
- consumers: MERISTEM-RUN-R007
- config: MERISTEM-RUN-R001.2
- docs: n/a: the rows, the plan and the contracts are the documentation
- observability: MERISTEM-RUN-R001.10
- security-privacy: MERISTEM-RUN-R002
- performance: MERISTEM-RUN-R001.12
- deploy: n/a: the run loop ships inside the meristem package with no separate unit
- non-goals: n/a: this spec holds no store, planner, router, retriever or policy

## Contradictions

- same-repo: C-1
- cross-repo-index: C-2
- constitution: none found against R-I; the loop applies received plans and limits
- ecosystem-boundaries: none found; meristem owns the in-run harness only
- C-1: `MERISTEM-RUN-R010` and `MERISTEM-RUN-R011` said no retrieval round reference exists under `meristem/`, yet `meristem/harness/retrieval_step.py:76` implements it. Resolution: decided D-2.
- C-2: `ARBORA-RELEASE-R003.4.7` was cited by a row and is not in the index or the arbora spec. Resolution: decided D-3.
- C-3: `MERISTEM-RUN-R004.1`, `MERISTEM-RUN-R005.1` and `MERISTEM-RUN-R010` require calls from `iterate_run` or `resolve_plan`, but no module under `meristem/graph/` calls `apply_projection` or `resolve_workflows`, and no loop applies a retrieval stop. Resolution: decided D-4.
- C-4: `MERISTEM-RUN-R001.13.2` names `TEXT_ONLY_VIOLATION`, which no code raises, and limits that differ from `AnonymousTextPolicy`. Resolution: decided D-5.

## Decisions

- D-1: Lowercase codes appear in the Outcome and the failure-mode cells. The gate takes only upper-snake codes in `Refuses:`.
- D-2: The code is the truth. Row text keeps its meaning, and the stale names and line numbers go to the owner in the author report.
- D-3: The missing arbora row stays cited. The arbora owner adds it to the index.

- D-3 (revised): The row now cites `ARBORA-RELEASE-R003.4.9`, the row that binds the governed caller.
- D-4: The rows keep their requirement. The wiring from the run loop stays required, and the rows state the current caller.
- D-5: The row keeps `TEXT_ONLY_VIOLATION` as required behaviour. The limits follow the arbora policy code.

## Alternatives

- Re-creating the retired boundary rows. Rejected: the alias file already maps them to `MERISTEM-RUN-` rows.
- Upper-casing the lowercase refusals. Rejected: it would invent codes the code never raises.
- Moving the host seams into this spec. Rejected: arbora, medulla and the SDK own them and the contracts name both sides.

## Review

- Author: spec-readiness author agent MER-A
- Reviewer: independent review lane (spec-review), 2026-12-11
- Hand-checked rows: MERISTEM-RUN-R001.1, MERISTEM-RUN-R001.2, MERISTEM-RUN-R001.4.2, MERISTEM-RUN-R001.6.3, MERISTEM-RUN-R001.13.2, MERISTEM-RUN-R002.4, MERISTEM-RUN-R003.1, MERISTEM-RUN-R004.1, MERISTEM-RUN-R005.1, MERISTEM-RUN-R006.1, MERISTEM-RUN-R007, MERISTEM-RUN-R008, MERISTEM-RUN-R009, MERISTEM-RUN-R010, MERISTEM-RUN-R011, MERISTEM-RUN-R018.2, MERISTEM-RUN-R018.4, MERISTEM-RUN-R019
- Hand-checked (R-8 resume): MERISTEM-RUN-R001.3, R001.4, R001.4.1, R001.4.3, R001.4.4, R001.4.5, R001.5, R001.5.1, R001.5.2, R001.6, R001.6.1, R001.6.2, R001.6.4, R001.6.5, R001.6.6, R001.6.7, R001.7, R001.8, R001.9, R001.9.1, R001.9.2, R001.9.2.1, R001.9.2.2, R001.10, R001.11, R001.12, R001.13, R001.13.1, R001.14, R001.15, R001.16, R001.17, R001.17.1 to R001.17.5, R002, R002.1, R002.2, R002.3, R002.5, R002.6, R012, R013, R014, R015, R016, R017, R018, R018.1, R018.3, R018.5, R018.6, R018.7
- R-1: R010 and R011 said no retrieval code exists; `meristem/harness/retrieval_step.py` implements both. Closed by: MERISTEM-RUN-R010
- R-2: R004.1, R005.1 and R006.1 said no caller or file exists; the code exists, but R004.1 and R005.1 have no run-loop caller. Closed by: decided D-4
- R-3: R003.1 omitted the refusal `STUDY_CONTENT_UNAVAILABLE`. Closed by: MERISTEM-RUN-R003.1
- R-4: Line cites across the rows were stale, and `read_run_history` lives in `conversation_history.py`. Closed by: MERISTEM-RUN-R001.9.2.1
- R-5: R009, R001.4.2 and R002.4 named absent or planned files and tests that exist or differ. Closed by: MERISTEM-RUN-R009
- R-6: R001.13.2 limits and the code `TEXT_ONLY_VIOLATION` disagree with arbora code. Closed by: decided D-5
- R-7: `ARBORA-RELEASE-R003.4.7` is missing; repointed to R003.4.9. Closed by: decided D-3
- R-8: Resumed the hand-check of the remaining rows (R001.3 to R001.17 with children, the R002 children, R007 and R012 to R018 with children): every local file:line cite was compared against the code line. Twelve stale cites are fixed: `PlanItem` to `meristem/host_ports.py:105`, `validate_dependency_plan` to `meristem/graph/dependency.py:795`, `HostPorts.caller` to `meristem/host_ports.py:699`, the `iterate_run` call site to `meristem/graph/runner.py:94`, `RunCheckpointPort` to `meristem/host_ports.py:662`, `RunPlan.initial_usage` to `meristem/graph/state.py:505`, `GraphState.metrics` to `meristem/graph/state.py:530`, the `TextOnlyModel` wrap to `meristem/graph/executor.py:143`, the `check_render_receipt` call to `meristem/graph/executor.py:611`, `_attachment_descriptor` to `meristem/graph/checkpoint.py:110`, `RunTask` to `meristem/graph/state.py:443` and `_execute_dependency_plan` to `meristem/graph/dependency.py:918`. The `main`/`check` cites of R012 and R013 were verified and are correct. The seven `arbora/` cites are cross-repository and stay with the arbora owner. Closed by: MERISTEM-RUN-R001

- Independent review (independent review lane (spec-review), 2026-12-11): mechanically verified all 78 rows against the code at the branch tip — every cited `file:line`, `file::symbol` and bound-test path resolves and each computed delivery_state is plausible — and deep-checked 6 of them semantically (Trigger/Outcome/Refuses vs implementation; bound tests assert the outcome, not just imports).
- No untrue row found: the semantic deep-check and the mechanical pass over every row agree with the code; the readiness lane's closures stand.

## In-run evaluation harness (R021)

The owner direction of 2026-12-13 gives meristem the in-run half of the agent-eval system: the
harness that runs eval cases from a frozen dataset through the real run loop. Recorded-trajectory
replay (R021.1), fault-injected tool calls (R021.2), multi-turn and memory drivers (R021.3),
adversarial injection (R021.4) and sandbox execution grading (R021.5) all live inside `iterate_run`
with fixture models and mode ports bound through `HostPorts`; the wiring is R021.6 and the hot-path
proof R021.7. The harness applies and never decides: dataset content, legality, scoring mode, fault
scripts and expectations are received values, verdicts come from the engine's oracles and facts
leave as events. The three public guides below drove the design (checks on final response AND
intermediate actions, deterministic grading, datasets from production traces, the same cases before
and after a change).

Sources:
- https://developers.openai.com/api/docs/guides/evaluation-best-practices
- https://developers.openai.com/api/docs/guides/agent-evals
- https://developers.openai.com/blog/eval-skills

### Grounding

- Entry point: `iterate_run` (`meristem/graph/executor.py:259`) under eval metadata; the mode
  modules land beside `meristem/harness/adversarial_verifier.py`.
- Existing code: `HostPorts` and its `tool_caller` port (`meristem/host_ports.py:682`),
  `RunCheckpoint` save/restore (`meristem/graph/checkpoint.py:222`), `trim_history`
  (`meristem/harness/conversation_history.py:221`), `RunPlan` (`meristem/graph/state.py:472`),
  the program sandbox (`meristem/runtime/program_sandbox.py`).
- Existing rows: R001.1 (the run request and plan), R001.6/R001.6.1 (the tool step and its caller
  port), R020.2 (deterministic replay), R017.x (media drop events, the pattern the drift share
  reuses).
- Cross-repo seams (in `contracts/eval-harness.md`): the engine's dataset facts
  (MEDULLA-DECISION-ENGINE-R904 family), the engine's trajectory oracle
  (MEDULLA-LEAN-JUSTIFICATION-R008) and the SDK's fault-injecting transport
  (SCION-CENTRALIZED-CAPABILITIES-R061.1).

### Assumptions

- A-1: the eval suite runs case by case on one `iterate_run` entry; the host drives the suite and
  meristem holds no scheduler. Status: open.
- A-2: fixture models are the recorded-plan fixtures of the existing tests; no new model stub
  framework. Status: open.
- A-3: the engine assembles the suite report from the emitted events; meristem stores nothing.
  Status: open.

### Gap sweep

- crud: R021.6 (one eval branch of the run entry; no new store, no report state)
- consumers: the arbora served eval operations drive the suite and read the emitted events
- config: no new knob; each case's received bounds apply (R021.1)
- docs: the seam contract `specs/run/contracts/eval-harness.md`
- observability: the grade events carry digests and verdict codes only
- security-privacy: injected content stays inside the run; grade events hold no prompt text
- performance: n/a: the suite is offline eval; every case inherits the run's budgets
- deploy: n/a: library code only
- non-goals: n/a: meristem decides nothing, stores no facts and runs no judge

### Contradictions

- same-repo: none found for R021; the replay path reuses `RunCheckpoint` determinism (R020.2) and
  the existing tool-caller port instead of a second runner.
- cross-repo-index: none found; the contract names one provider per capability.
- constitution: none found; meristem stays the applier of received decisions.
- ecosystem-boundaries: none found; facts stay in medulla, transports in the SDK, the harness here.

### Alternatives

- Grading inside the harness with local rules. Rejected: the addendum routes legality to the
  engine's formal oracles; a local grader is a second judge the harness would have to maintain.
- A separate eval runner beside `iterate_run`. Rejected: the eval must exercise the real run loop;
  a second runner would test the test.

### Review

- Author: the eval-specs lane
- Reviewer: pending
