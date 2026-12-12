# MERISTEM-HARNESS-CYCLE — Research

## Grounding

- Cycle entry: `meristem/graph/harness_cycle.py:692` (`run_cycle_tick`) runs one propose, probe, compose, persist and reflect tick.
- Host entry: `meristem/graph/harness_cycle.py:857` (`drive_cycle_tick`) is the function the host provider reaches.
- Propose: `meristem/graph/harness_cycle.py:112` (`propose`) builds one candidate per returned library version.
- Probe: `meristem/graph/harness_cycle.py:184` (`probe_candidates`) runs each candidate under one shared condition.
- Compose and persist: `meristem/graph/harness_cycle.py:446` (`compose`) and `:510` (`persist`).
- Stage allocation: `meristem/graph/harness_cycle.py:387` (`run_stage`) runs one stage under a received allocation.
- Run state machine: `meristem/graph/state.py:46` (`RunStatus`) and `meristem/graph/state.py:207` (`transition`).
- Recursive runner: `meristem/rlm/runner.py:283` (`_run_drained`) and `meristem/rlm/runner.py:342` (`run_rlm`).
- Tool subset: `meristem/harness/harness_config.py:90` (`check_tool_allowed`) enforces the received subset.
- Engine port: `meristem/host_ports.py:434` (`EngineDecisionPort`) is the received decision port that the consumer rows use.
- Seam contracts: `contracts/arbora.md:1`, `contracts/medulla.md:1` and `contracts/held-output.md:1` hold the provider shapes.
- Store: none; `meristem/graph/harness_cycle.py:510` (`persist`) writes through host callables and keeps no state.

## Assumptions

- A-1: Medulla owns versioned components, lessons and the contrast decision. Status: resolved-by-fact `spec.md:16`. Decision: the cycle applies the received answer and ranks nothing locally.
- A-2: Refusal strings of the consumer rows are lowercase. Status: decided D-1. Decision: rows name them in the Outcome and use `Refuses: none.` unless an upper-snake code exists in the code.
- A-3: Rows that cite a line number may be stale. Status: decided D-2. Decision: the code is the truth and the author report lists the stale rows.
- A-4: A planned test file is marked planned in its row. Status: decided D-3. Decision: no test file is created by this spec edit.

## Gap sweep

- crud: MERISTEM-HARNESS-CYCLE-R001.5
- consumers: MERISTEM-HARNESS-CYCLE-R001.11
- config: MERISTEM-HARNESS-CYCLE-R054
- docs: n/a: the rows, the plan and the three contracts are the documentation
- observability: MERISTEM-HARNESS-CYCLE-R084.1
- security-privacy: MERISTEM-HARNESS-CYCLE-R054
- performance: MERISTEM-HARNESS-CYCLE-R001.15
- deploy: n/a: the cycle ships inside the meristem package with no separate unit
- non-goals: n/a: this spec stores no component version or lesson and ranks no candidate locally

## Contradictions

- same-repo: C-1, C-2
- cross-repo-index: none found; every cited row of another repository exists in the index
- constitution: none found against R-I; the cycle applies received decisions and stores nothing
- ecosystem-boundaries: none found; medulla owns facts and decisions and meristem owns the in-run harness
- C-1: `MERISTEM-HARNESS-CYCLE-R097` and `MERISTEM-HARNESS-CYCLE-R103` listed each other as dependencies. Resolution: decided D-4.
- C-2: The skill-scaffolding consumer wrote `skills/<candidate_id>/SKILL.md` from an unsanitised served `candidate_id`, so a `..` id could escape the skills root. Resolution: resolved — `MERISTEM-HARNESS-CYCLE-R041.3` validates every id against the closed pattern and the resolved-target containment before any row is written (`meristem/harness/served_answers.py:123` and `:130`, landed in `af3a533b3`).

## Decisions

- D-1: Lowercase codes appear in the Outcome and the failure-mode cells. The gate takes only upper-snake codes in `Refuses:`.
- D-2: The code is the truth. Row text keeps its meaning, and the stale names and line numbers go to the owner in the author report.
- D-3: `tests/rlm/test_run_cancelling.py` is marked planned in `MERISTEM-HARNESS-CYCLE-R086.3`, because the file does not exist.
- D-4: `MERISTEM-HARNESS-CYCLE-R103` depends on `MERISTEM-HARNESS-CYCLE-R016.1` only. `MERISTEM-HARNESS-CYCLE-R097` keeps its dependency on R103.
- D-5: `MERISTEM-HARNESS-CYCLE-R041.3` refuses with the lowercase `ConsumerRefused` strings `skill_candidate_id_invalid` and `skill_candidate_path_escape` (`meristem/harness/served_answers.py:126` and `:135`). Per D-1 the row states `Refuses: none.` and names both codes in the row text, as R041.1 and R041.2 do.
- D-6: A consumer function with no in-repo caller is an owner gap, not an untrue row: the row owns the behaviour the code provides, and the wiring into the run loop is recorded in Review R-4 for the owner.

## Alternatives

- Local ranking of candidates in the harness. Rejected: the measured contrast is the authority and medulla decides.
- Storing component versions in meristem. Rejected: medulla owns versioned components and lessons.
- Upper-casing the lowercase refusals. Rejected: it would invent codes the code never raises.

## Review

- Author: spec-readiness author agent MER-A
- Reviewer: independent review lane (spec-review), 2026-12-11
- Hand-checked rows: every row of `requirements.md` from `MERISTEM-HARNESS-CYCLE-R001.1` to `MERISTEM-HARNESS-CYCLE-R103` (chunks 01-03); every local `file:line` cite was compared against the code line, and each disputed row of the disagreement checklist was re-verified against the code.
- R-1: `MERISTEM-HARNESS-CYCLE-R062` listed no engine refusal codes; `meristem/harness/technique_benchmark.py:41` raises `TECHNIQUE_UNKNOWN` and `meristem/harness/default_consumers.py:524` raises `TECHNIQUE_MEASURE_UNAVAILABLE`, and the row now lists both. Closed by: MERISTEM-HARNESS-CYCLE-R062
- R-2: The skill-scaffolding rows described an unsanitised served `candidate_id` reaching the file write. The validation landed in `af3a533b3`: `MERISTEM-HARNESS-CYCLE-R041.3` checks the closed pattern and the resolved-target containment before any row is written (`meristem/harness/served_answers.py:123` and `:130`); C-2 is resolved and the row states `Refuses: none.` with the two lowercase codes in the row text per D-5. Closed by: MERISTEM-HARNESS-CYCLE-R041.3
- R-3: About forty rows cited modules, functions or line numbers that no longer match the code: planned modules that landed elsewhere (`skill_scaffold.py`, `loop_step.py`, `trajectories.py`, `branches.py`, `session_notes.py`, `session_episodes.py`, `agent_lifecycle.py`, `feedback_loop.py`, `local_model_receipt.py`, `received_rank.py`), stale call sites (`executor.py:246` is now `:630`, the `dependency.py:817-1035` region is the scheduler `_execute_dependency_plan` at `:918` and `iterate_dependency_plan` at `:1815`), `ToolStepResult` living in `meristem/host_ports.py:64` rather than `meristem/graph/state.py`, and `run_dependency_graph` renamed to `iterate_dependency_plan`. Every row now names the current element with a current cite. Verified true and left unchanged: `MERISTEM-HARNESS-CYCLE-R102` (`meristem/graph/events.py:110` validator, `meristem/graph/browser_tier.py:33` no-host refusal), `MERISTEM-HARNESS-CYCLE-R089.2` (6.0.0 shipped, `CHANGELOG.md:48`, `tests/test_release_metadata.py` exists), `MERISTEM-HARNESS-CYCLE-R090` (`pyproject.toml:92`, `.config/pre-commit.yaml:57`), the run state-machine rows (`meristem/graph/state.py:46`, `:207`, `:123`, `:42`) and every bound test file cited by the rows. The `arbora/` line cites are cross-repository and stay with the arbora owner. Closed by: MERISTEM-HARNESS-CYCLE-R001
- R-4: Owner gaps recorded, not row untruths (decided D-6): the consumer family (`MERISTEM-HARNESS-CYCLE-R004.1` to `MERISTEM-HARNESS-CYCLE-R017.x` and the served-answer consumers in `meristem/harness/served_answers.py`, `memory_routes.py`, `trajectory.py`, `run_outcomes.py`) exists in the code but has no in-repo caller yet, and `apply_harness_config` (`meristem/harness/harness_config.py:44`) plus `check_tool_allowed` (`:90`) are called only from tests; the tool-subset refusal in the run loop is the inline check at `meristem/graph/dependency.py:1305`. Closed by: decided D-6

- Independent review (independent review lane (spec-review), 2026-12-11): mechanically verified all 218 rows against the code at the branch tip — every cited `file:line`, `file::symbol` and bound-test path resolves and each computed delivery_state is plausible — and deep-checked 6 of them semantically (Trigger/Outcome/Refuses vs implementation; bound tests assert the outcome, not just imports).
- R-5: The MERISTEM-HARNESS-CYCLE-R086 rollup cited a composite L3 root test (`test_run_cancelling.py::test_cancel_drains_through_cancelling_to_stopped_cancelled_and_refuses_finish`) that exists as no single def; the cancel-drain and finish-refusal behaviour is bound by children .1/.2 (`test_cancel_moves_running_to_cancelling_then_stopped_cancelled`, `test_finish_during_cancelling_is_refused`). Marked the root cite `(planned)` and recorded the child bindings. Closed by: MERISTEM-HARNESS-CYCLE-R086
