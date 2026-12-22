# Seam: a comparison run submits findings to the engine

Governing spec: [spec.md](../spec.md).
Provider: medulla MEDULLA-DECISION-ENGINE-R707.7.2
Consumer: meristem MERISTEM-HARNESS-CYCLE-R023.2

## Wire shape

The engine decision port sends `ComparisonRecord` with the ops `open`, `add` and `seal`. A batch holds at most 500 findings and names `expected_revision`. The answer is `{comparison_id, state, revision}`. The run sends no `review` op.

## Refusal codes

`COMPARISON_REVISION_CONFLICT`, `COMPARISON_SOURCE_REQUIRED`, `COMPARISON_LEVEL_PENDING` and `TRANSITION_REFUSED` pass through from the engine. `ENGINE_DECISION_UNAVAILABLE` is local: no port is bound.

## Authoritative types

medulla `ComparisonOp` and `ComparisonFinding` in `crates/medulla-decision-statistical-types/src/decision/comparison.rs`.

## Test vectors

`tests/harness/test_comparison_run.py::test_findings_are_added_per_stage_and_a_stopped_run_resumes`.
