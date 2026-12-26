# MERISTEM-RUN — Research

## Grounding

- Entry: `meristem/graph/executor.py:259` (`iterate_run`) runs one agent run from a received plan.
- Executor class: `meristem/graph/executor.py:870` (`AgentRunExecutor`) is the host-facing run entry.
- Graph entry: `meristem/graph/runner.py:103` (`execute_graph`) wraps the run for arbora.
- Fallback plan: `meristem/graph/own_settings.py:111` (`default_run_plan`) builds a plan without a host decision port.
- Media: `meristem/graph/media.py:97` (`reserve_images`) reserves the image token cost before the first model request.
- Attachments: `meristem/graph/executor.py:222` (`_attachment_input`) enforces the received input grant.
- Workspace: `meristem/runtime/workspace.py:130` (`DevWorkspace`) holds `apply_projection` for the projection rows.
- Workflows: `meristem/harness/plan.py:377` (`resolve_workflows`) reads the received workflow registry.
- Replay: `meristem/harness/replay_intake.py:29` (`admit_replay_events`) admits replayed events.
- Retrieval: `meristem/harness/retrieval_step.py:76` (`run_retrieval_round`) and `:112` (`read_discover_verdict`) apply the retrieval verdicts.
- Host seams: `contracts/arbora.md:1`, `contracts/medulla.md:1`, `contracts/scion-sdk.md:1` and `contracts/repository-manager.md:1` hold the shapes the run consumes.
- Retired ID aliases: `.config/spec-aliases.toml:5` maps the former `MERISTEM-BOUNDARY-` and `AU-BOUNDARY-` rows onto `MERISTEM-RUN-` rows.
- Store: none; `meristem/graph/state.py:743` reads only the request and the bundle configuration.
- Computer-use tier: `meristem/runtime/computer_use_tier.py:16` (`ComputerUseDriver`) is the driver protocol a run binds; `meristem/runtime/bridge.py:109` (`ActionDispatcher.dispatch`) routes a `ComputerUseAction` to the driver at `meristem/runtime/bridge.py:448`.
- Action and observation envelopes: `meristem/runtime/events.py:135` (`ComputerUseAction`) and `meristem/runtime/events.py:258` (`ScreenObservation`) hold the shapes the loop carries.
- Approval wait: `meristem/graph/dependency.py:322` (`_await_approval`) is the approval wait the computer-use act step reuses; arbora binds the port (`ARBORA-OPS-R898.4`).
- Parallel scheduler: `meristem/harness/task_graph.py` backs `MERISTEM-RUN-R021`; the computer-use fan-out reuses the same scheduler and budget.
- Host ports: `meristem/host_ports.py:682` (`HostPorts`) holds the bindings and `meristem/host_ports.py:742` (`approval_waiter`) is the accessor pattern the new computer-use ports follow.
- Phase targets: `MERISTEM-RUN-R022.1` states the measured p50/p95 ceilings per phase; the received per-run budgets default to the p95 ceilings.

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
- D-6: The state id, the effect marker and STALE_OBSERVATION are consumed from the target surface and never derived. The owning rows land with the sibling lanes; this spec states the consumption side and lists the cross-repo dependencies in its review notes.
- D-7: The per-run phase budgets default to the baseline p95 ceilings (observe 300, decide 12100, act 105 and verify 10 ms). The p50 targets are the reporting ceilings of the sample set, and an over-budget phase emits an event instead of failing the step.
- D-8: The target class is received and decides the lifecycle branch. A run never opens a session and never asks for consent, because only the host can show who asks.
- D-9: `HUMAN_CONTROL` suspends and does not fail, because the person can hand control back. The other stop codes fail the task.
- D-10: A checkpoint holds no screen content. A resumed run observes again, which costs one observation and leaks nothing.

## Alternatives

- Adding durability modes that write after a step, in the background or at exit. Rejected: the in-flight marker plus the after-step snapshot is already stronger.
- Extending the approval waiter with a value. Rejected: it holds a live process while it waits.
- New methods on the checkpoint port for effects. Rejected: effects need a record per key and an optional binding.

- Re-creating the retired boundary rows. Rejected: the alias file already maps them to `MERISTEM-RUN-` rows.
- Upper-casing the lowercase refusals. Rejected: it would invent codes the code never raises.
- Moving the host seams into this spec. Rejected: arbora, medulla and the SDK own them and the contracts name both sides.
- Creating a new spec family for computer use. Rejected: the run family owns the in-run loop and the anti-sprawl rule extends an existing family first.
- Deriving an action effect from its op name. Rejected: the verb/effect rules take the declared marker, and a name table can override a declaration.
- Retrying a stale action with the same state id. Rejected: a stale id means the observation is superseded; the loop re-observes instead.
- A live latency test in the unit suite. Rejected: the suite stays under one second per test; the phase recording and the overrun events are the enforcement the named test proves.
- A hard per-run timeout at the p95 ceilings. Rejected: the decide tail reflects route load, and failing a run there would hide the regression the targets exist to report.
- Resetting a person's host after a failed task. Rejected: a reset destroys the person's own work.
- Waiting in a loop until the person is idle. Rejected: the agent would take control back without being asked.

## Competitive techniques and targets

Techniques are described without names; every number is a starting default that a measurement replaces.

- Per-node retry. A specialist orchestrator attaches an attempt count, a growing delay, a jitter and an error filter to each node. Our rows copy the shape and add what a store-less harness can prove: the delay is a pure function of run id, step id and attempt, so a replay computes the same schedule, and the attempt count is checkpointed, so a crash does not reset it. Target derivation: 100 injected failures over 20 tasks with up to 8 attempts, each delay equal to the formula to 1 ms, and 50 kill points, which covers each phase boundary of the attempt machine several times.
- Interrupt and resume with a value. A specialist orchestrator pauses a node, hands a payload to the caller and resumes by restarting the node from its beginning, so effects written before the pause run again. Our node journals those effects first (the effect journal row) and resumes after the pause, never from the node's start, and the suspended run holds no process. Targets: 0 duplicates in 1000 seeded runs (the count that bounds the duplicate rate below 0.3 percent at 95 percent confidence when none is seen), 0 CPU and 0 writes while suspended, resume to first step at most 500 ms at p95 (about twice the engine's checkpoint read at 1 MiB plus one scheduler tick).
- Time travel. A specialist orchestrator reads any stored checkpoint and forks a thread from it with edited state. Ours reads any of the 64 retained engine revisions, forks to a new run with a fresh identity and no inherited receipts, and records the patch by digest. Target: fork start at most 300 ms at p95 with a 1 MiB checkpoint, one engine fork (20 ms target) plus one read and one write of the snapshot.
- Dynamic fan-out. A specialist orchestrator spawns one task per element of run-time data. Ours expands children from the stored prerequisite output, gives each its own slot, retry and effect keys, and refuses an over-large fan-out instead of truncating. Target: 64 children with 5 percent injected failures, 20 kill points, and a checkpoint of at most 1 MiB, which leaves about 16 KiB per child.
- Exactly-once resume. A specialist orchestrator documents that a restarted node repeats its effects and advises idempotent code. Ours journals each effect through the engine so a resolved effect is taken from the record and an uncertain one is reconciled or refused. Target: 0 duplicate effects and 0 lost completed steps in 1000 seeded crash runs over the four phase boundaries; at most 1 extra engine call per effect.
- Checkpoint cost and durability modes. A specialist orchestrator offers three durability modes (write after each step, in the background, or at exit) to trade safety for speed. They are not adopted: the harness already writes an in-flight marker before each effect and a snapshot after it, which is stronger than writing only after a step, and a background or exit write would reopen the uncertain-step window. The cost lever is a delta checkpoint instead: only the changed task slots and a base revision, with a full snapshot every 16 saves. Target: median bytes per save at most 10 percent of the full snapshot (a changed slot is about 4 percent of a 1 MiB state at 40,000 bytes per step) and a restore equal bit for bit.
- Dependency note. The delta needs the engine to accept a base revision and fold it. No engine row owns that today; it is recorded in contracts/medulla.md and is reported to the orchestrator.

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
- Hand-checked (computer use): MERISTEM-RUN-R022 to MERISTEM-RUN-R022.10 — every cited `file:line` was compared against the code at the branch tip; the planned module, fields and tests are marked planned. The independent review of these rows is open; the lane's review notes carry it.
- R-9: The step log could reach a checkpoint with screen excerpts in it. Closed by: MERISTEM-RUN-R022.13
- R-10: Every target was treated as disposable, so a run could reset a person's host. Closed by: MERISTEM-RUN-R022.11
