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

## Computer-use plan-act loop (R022)

### Sources

- The reference behaviour is the MIT-licensed open-source macOS app freefall: https://github.com/walidboulanouar/freefall — its README, docs and timing sources were read in full; this section cites it here only, and no row names it. The rows take from it: the planner writes one command per line and each line executes as it completes, acting before speech ends, change-gated frames with per-frame digests, the six timing clocks (observation, transport, inference, dispatch, app response, feedback) with replay and bench, and the pause on user input and the escape double-tap hard stop.
- The reference's published measurements (single runs, from its docs): the dispatch clock (line complete to OS event posted) at 1.1 to 2.4 ms median; the pointer lane at about 0.95 s per step on a laptop-class ARM host and about 0.13 s per step on a desktop GPU-class target; five typed judgments at 736 ms versus 2,619 ms for first text. Its roadmap says full benchmarks are unpublished, so every budget in R022 is a proposal, not a measurement of this ecosystem (A-1).
- The owner requirement (lane task, 2026-12-14): near real time is hard — capture, the loop and injection run on the user's machine in the host client's process with the systems-manager connector; no server hop per action; streaming execution acts on each completed command line while the model is still writing and acts before speech ends; the six clocks are recorded per action and the bench proves every budget.

### Grounding

- Entry: `iterate_run` at meristem/graph/executor.py:259; the run event emission at meristem/graph/executor.py:218.
- Ports: `HostPorts` at meristem/host_ports.py:682 — the planner model provider (`models`, :709), the run event sink (`events`, :710), the engine decision port (`engine_decision`, :719) and the tool caller (`caller`, :699); the plan shape is `RunPlan` at meristem/graph/state.py:472.
- Existing rows: MERISTEM-RUN-R001.1 (the run entry the mode rides), MERISTEM-RUN-R020.2 (the replay determinism the session replay extends).
- Cross-repo seams (named on both sides): the systems-manager local-control connector serves the capture and injection planes in the host process (its research.md names MERISTEM-RUN-R022.1 as the loop caller), the axil desktop client hosts this loop in its process (its R024.1 bundles the connector), the arbora door serves admission and the confirmation round trip, and the medulla decision engine answers the bounded typed decisions (step-done, plan-stale) through the engine decision port; those sibling rows are filed on this lane's branches.

### Assumptions

- A-1: The four budgets (capture-to-submit p95 120 ms, dispatch p95 25 ms, pause p95 100 ms, hard stop p95 250 ms) are proposals derived from the reference's published measurements, pending owner review. Status: decided D-1. Decision: file them as bench thresholds now; the owner may adjust by row edit; the bench fails the gate above the filed number.
- A-2: This bench measures the budgets end to end through the loop in-process; the plane-side and host-process-side segments carry their own bench rows in the sibling repos, and the numbers agree across the three. Status: decided D-2. Decision: one number per budget in all three repos, each bench owning its segment.
- A-3: The six clock names follow the reference's clock vocabulary. Status: resolved-by-fact `src/freefall/clock.py:1` (the reference repo's own file). Decision: keep the six names as the loop's vocabulary; a seventh clock would need a row edit.
- A-4: The plan-stale and step-done answers are the engine's bounded typed decisions; the loop applies them and holds no decision logic. Status: decided D-3. Decision: the loop reads the engine decision port only; a local staleness rule inside the loop is rejected as a second judge.

### Gap sweep

- crud: n/a: the loop stores nothing; the engine stores the clock facts.
- consumers: MERISTEM-RUN-R022.7 (the bench reads the emitted events); the host client reads the companion state through its own rows.
- config: no new knob; the budgets live in the bench and the modes arrive with the run request.
- docs: the quickstart of this family names the proof commands.
- observability: MERISTEM-RUN-R022.5 (the six clocks as trace events).
- security-privacy: n/a: the loop sees digests and command lines, never frame pixels or transcript text beyond the run input.
- performance: MERISTEM-RUN-R022.7 (the four filed bounds).
- deploy: n/a: library code inside the host client's process.
- non-goals: n/a: the loop decides nothing, stores nothing and serves no door; planning stays with the planner model, decisions with the engine, planes with the connector.

### Contradictions

- same-repo: none found for R022; the streaming dispatch and the replay determinism (MERISTEM-RUN-R020.2) agree because a replay compares recorded events and dispatches nothing.
- cross-repo-index: none found with pipelines-hook spec-id-index; the sibling rows are named on both sides in the prose and in this section.
- constitution: none found; the loop applies received plans and received decisions (the run family's existing rules).
- ecosystem-boundaries: none found; planes in the connector, loop here, decisions in the engine, the door in arbora, the experience in the client.

### Alternatives

- Waiting for the model response to end before dispatching any line. Rejected: the owner requirement is streaming execution — act on each completed line while the model is still writing; a whole-response wait adds the full generation time to every action.
- A loop-side staleness rule beside the engine's plan-stale decision. Rejected: a second judge would have to be kept in sync with the engine's question kind; the loop applies the decision it receives.
- Waiting for the utterance to end before acting. Rejected: acting before speech ends is an owner requirement; the no-wait ordering dispatches completed lines while the voice stream is still open.

### Review

- Author: the voice-screen-specs lane
- Reviewer: independent review lane (spec-review), review before merge
