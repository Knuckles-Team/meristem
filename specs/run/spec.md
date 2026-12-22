# MERISTEM-RUN — Agent run loop and ownership guards

Owner: meristem. Cross-repo IDs: MEDULLA-DECISION-ENGINE-R134, ARBORA-HOST-R007.
Public provenance: the rows of this spec and the contracts in [contracts/](contracts/) hold all required detail.

## Delivery mapping

Component: Agent run loop
Part: au.run — Agent run loop
Depends-on: MEDULLA-DECISION-ENGINE-R134, ARBORA-HOST-R007
Code: ../../meristem/graph/executor.py ../../meristem/rlm/runner.py ../../meristem/harness/plan.py

## User Scenarios & Testing

### User Story 1 - Run a task through the host (Priority: P1)

A developer runs a task through arbora. Meristem executes the run: it applies the received plan, enforces the received limits and budget, publishes events through host ports and resumes from a host checkpoint. The operator sees each step, its cost and why a run stopped.

**Acceptance Scenarios**:

1. **Given** a host plan, **When** the run starts, **Then** the plan sets the model, tools and limits and the run stops at its budget.
2. **Given** no host decision port, **When** the run starts, **Then** it uses the documented fallback plan or fails closed.
3. **Given** an invalid received decision or receipt, **When** the run starts, **Then** it refuses with a typed code and zero model requests.
4. **Given** a run that reaches an interrupt node, **When** the process is dropped and a host presents a valid value 24 hours later, **Then** a new process continues with that value and repeats no earlier effect; a failed task is retried by its own received policy, a map fans out over run-time data, and a retained revision can be forked.

### User Story 2 - Keep ownership where it belongs (Priority: P2)

A maintainer adds code to the repository. The ownership guards reject a module under another owner's path, an unlisted package directory, a second configuration reader and any module released to another owner.

**Acceptance Scenarios**:

1. **Given** a new module outside the owner registry, **When** the guard runs, **Then** it fails and names the module.
2. **Given** a released capability, **When** the removal census runs, **Then** the package, import and script are absent.

### Edge Cases

- A binding that cannot resolve fails the step with a typed failure and no model retry.
- A missing host port never silently falls back to a local store.

## Requirements

- **FR-001**: The harness applies the received plan, limits, checkpoint and events through host ports and decides nothing. Rows: `MERISTEM-RUN-R001`.
- **FR-001a**: The harness carries admitted image input to the model, refuses or falls back by the received mode, records images by digest and counts them in the budget. Rows: `MERISTEM-RUN-R017`.
- **FR-001b**: The harness applies received branch, join, decision and approval-wait steps through host ports and decides nothing. Rows: `MERISTEM-RUN-R018`.
- **FR-001c**: A named run plan is the host's decision, taken by medulla's decision engine; the harness applies it and holds no plan catalog of its own. Rows: `MERISTEM-RUN-R019`.
- **FR-001d**: The harness runs a received computer-use task as an observe/decide/act/verify cycle against a host-bound target: every action carries the state id of its observation, a stale id is refused with the named error STALE_OBSERVATION, state-changing and unmarked actions wait at the approval step, the step log stays within the received excerpt and page sizes, independent steps run in parallel up to the received limit, the target sandbox moves through create, snapshot, reset and destroy, and only the coordinator declares success. Rows: `MERISTEM-RUN-R022`.
- **FR-001e**: On a person's or an operator's own host the harness works inside a received session, issues no lifecycle command, stops when the person takes control or the session ends, and keeps screen content out of every event, trace, result and checkpoint. Rows: `MERISTEM-RUN-R022.11`, `MERISTEM-RUN-R022.12`, `MERISTEM-RUN-R022.13`.
- **FR-002**: The harness consumes the engine decisions it receives and refuses an invalid one. Rows: `MERISTEM-RUN-R002`, `MERISTEM-RUN-R003`, `MERISTEM-RUN-R004`, `MERISTEM-RUN-R005`, `MERISTEM-RUN-R006`, `MERISTEM-RUN-R007`, `MERISTEM-RUN-R009`, `MERISTEM-RUN-R010`, `MERISTEM-RUN-R011`.
- **FR-003**: The ownership guards reject drift from the recorded owners. Rows: `MERISTEM-RUN-R008`, `MERISTEM-RUN-R012`, `MERISTEM-RUN-R013`, `MERISTEM-RUN-R014`, `MERISTEM-RUN-R015`, `MERISTEM-RUN-R016`.
- **FR-004**: A task carries its own received retry policy, bound into the plan digest and counted in the checkpoint. Rows: `MERISTEM-RUN-R023`.
- **FR-005**: An interrupt node pauses with a payload, releases the process and resumes with a validated value without repeating earlier effects. Rows: `MERISTEM-RUN-R024`.
- **FR-006**: A run can be resumed or forked from any retained checkpoint revision with a recorded lineage and no inherited effects. Rows: `MERISTEM-RUN-R025`.
- **FR-007**: A map task fans out over data decided at run time with checkpointed children, ordered gathering and a refused over-large fan-out. Rows: `MERISTEM-RUN-R026`.
- **FR-008**: In-run model and tool effects are journaled through the host's effect journal so a resumed run repeats none and reconciles or refuses an uncertain one. Rows: `MERISTEM-RUN-R027`.
- **FR-009**: Checkpoint saves publish only changed slots with a base revision and a periodic full snapshot, and restore is unchanged. Rows: `MERISTEM-RUN-R001.8.1`.

## Success Criteria

- **SC-001**: Every row has a passing bound test at the merged head. Rows: `MERISTEM-RUN-R001`, `MERISTEM-RUN-R016`.
- **SC-002**: Seeded fault injection of 100 transient failures over 20 tasks recovers within the declared attempts with the exact event count. Rows: `MERISTEM-RUN-R023`.
- **SC-003**: A run suspended 24 hours of injected clock resumes on another process equal to an uninterrupted run with 0 duplicate effects in 1000 seeded runs. Rows: `MERISTEM-RUN-R024`.
- **SC-004**: A fork of a 12-step run reproduces the prefix by digest and re-executes the suffix; 100 forks leave 64 retained revisions. Rows: `MERISTEM-RUN-R025`.
- **SC-005**: A 64-way map with 5 percent injected failures completes in input order, survives 20 kill points and fits one checkpoint. Rows: `MERISTEM-RUN-R026`.
- **SC-006**: 1000 seeded crash runs show 0 duplicate effects, 0 lost completed steps and at most 1 extra engine call per effect. Rows: `MERISTEM-RUN-R027`.
- **SC-007**: Median bytes per save are at most 10 percent of the full snapshot for runs of at least 20 steps and restore is bit-equal. Rows: `MERISTEM-RUN-R001.8.1`.

## Why a new spec

Search: `git grep -n "run loop" -- specs` found the run-loop rows only in the former boundary spec, whose remaining content was ownership decisions. No other spec owns the in-run harness loop, its host ports or the ownership guards, so they live here. The ownership decisions moved to the contracts.

## Assumptions

- The host binds every port a run needs; a missing port is a refusal, not a local default.
- A-1: medulla's decision engine serves the choice of a named run plan (its instructions and tool names), which arbora's `decide_run` asks for and returns as the `RunPlan`. Status: open. The medulla row is filed with medulla's lanes; until it lands, a named plan reaches a run only from a host provider that supplies it, and never from a meristem default.

## Scope and interfaces

Owned: the run loop, host ports, scaffold, dependency execution, history and checkpoint consumption, and the guards. Contracts: [arbora](contracts/arbora.md), [medulla](contracts/medulla.md), [scion-sdk](contracts/scion-sdk.md), [repository-manager](contracts/repository-manager.md). Non-goals: any store, planner, selector, router, retriever, policy or served surface.

## Traceability

| Label | Rows | Design section | Test ID | Evidence |
|---|---|---|---|---|
| FR-001 | `MERISTEM-RUN-R001` | plan.md Production caller chain | T001 |  |
| FR-001c | `MERISTEM-RUN-R019` | plan.md Production caller chain | T078 |  |
| FR-004 | `MERISTEM-RUN-R023` | plan.md Amendment 2026-12-18 | T083 |  |
| FR-005 | `MERISTEM-RUN-R024` | plan.md Amendment 2026-12-18 | T084 |  |
| FR-006 | `MERISTEM-RUN-R025` | plan.md Amendment 2026-12-18 | T085 |  |
| FR-007 | `MERISTEM-RUN-R026` | plan.md Amendment 2026-12-18 | T086 |  |
| FR-008 | `MERISTEM-RUN-R027` | plan.md Amendment 2026-12-18 | T087 |  |
| FR-009 | `MERISTEM-RUN-R001.8.1` | plan.md Amendment 2026-12-18 | T088 |  |
