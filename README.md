# Meristem

**The in-run agent harness.** Meristem supports and guides agent execution
through explicit dependency DAGs and received ordered plans. Inspired by
espalier-trained growth, it provides structure for execution, not model-weight
training. It applies the decisions it is given; it does not store, decide,
serve or connect on its own.

Meristem is distributed, imported and run as `meristem` (repository `Knuckles-Team/meristem`).

[![PyPI - Version](https://img.shields.io/pypi/v/meristem)](https://pypi.org/project/meristem/)
[![Build](https://github.com/Knuckles-Team/meristem/actions/workflows/release.yml/badge.svg)](https://github.com/Knuckles-Team/meristem/actions/workflows/release.yml)

<!-- video:start -->
<!-- video:end -->

## What it contains

| Module | What it does inside one run |
|---|---|
| `meristem.graph` | Applies a received ordered plan or dependency DAG. It enforces task slots and shared budgets, and emits ordered execution events. |
| `meristem.rlm` | Runs recursive model queries with shared request and tool limits and bounded concurrent model requests. |
| `meristem.harness.edit_engine` | Parses model-proposed edits (search/replace blocks, unified diffs), applies them with graduated matching, and re-prompts on malformed or unmatched edits. |
| `meristem.harness.contract_validator` | Checks a tool call's pre-conditions and its output's schema and verifier. |
| `meristem.harness.constraint_engine` | Enforces hierarchical constraints on tool calls (prompt, tool description, middleware, implementation) and escalates repeated violations. |
| `meristem.harness.quality_gates` | The pre-emit gate: antipattern detection, a preflight checklist and a multi-dimensional critique, in warn or block mode. |
| `meristem.runtime` | The developer workspace: typed actions and observations, a stateful shell, local and container backends, a policy gate it is given, and the browser and computer-use tier ports. |
| `meristem.harness.program_tool` | Makes every tool of a run a function inside one program, with bounds, events and faults that can be corrected in one turn. |
| `meristem.host_ports` | The protocols the host fills: native and remote toolsets, tool clients, outbound credentials, delegated identity, the fleet catalog and the session keepalive. Without a host every binding port fails closed. |
| `meristem.core.paths` | Resolves the platform config, data, cache and log directories (`ARBORA_CONFIG_DIR`, XDG). |

## Where everything else lives

- **[Medulla](https://github.com/Knuckles-Team/medulla)**: facts, records,
  vocabulary, storage and queries, ingest, retrieval, reasoning, memory, decisions, and
  learning (evaluation, harness evolution, reward and trace records).
- **[Arbora](https://github.com/Knuckles-Team/arbora)**: admission, auth, served
  operations (MCP, REST, A2A), messaging front-ends, the registry and the multiplexer.
  Arbora hosts this harness and registers the `host_ports` providers.
- **[Scion SDK](https://github.com/Knuckles-Team/scion-sdk)**:
  connector contracts, transports, the A2A protocol library and connector helpers.

## Install and use

```bash
pip install meristem
```

```python
from meristem.runtime import create_workspace
from meristem.runtime.events import CmdRunAction, TestRunAction

async with create_workspace(run_id="r1", isolation="host") as ws:
    await ws.act(CmdRunAction(command="git status"))
    result = await ws.act(TestRunAction(selector="tests"))
```

## Tools run inside a program

A run with tools offers the model one tool for execution, `run_code`. Every tool of the
plan, the host or a client is a typed function inside it. The model writes a short Python
program that calls the tools, and only the last line of the program goes back to the model.
Each call inside passes the same checks, limits and records as a call of its own, and a call
that waits for a person waits in its line. `ProgramBounds` (`HarnessConfig.program`) sets
time, memory, calls, changes and printed text for each program.

The reuse of a stored program (`program_reuse`) is not offered by arbora yet. Each run writes its own program.

The program is not Python of this process. An interpreter in a worker process runs it, with
an empty environment and without a way to files, network or other programs. How much holds
that wall depends on the system:

| System | Layers around the interpreter |
|---|---|
| Linux | A process of its own, a filter that admits only a list of system calls, a rule for files (from kernel 5.13), and own namespaces where the host admits them. |
| macOS, Windows | A process of its own and the bounds of the interpreter. There is no filter: a fault in the interpreter would reach what the user of the process can reach. |

`meristem.core.program_worker.missing_layers()` tries a real start and names each layer that
is missing here, with the reason. `ProgramBounds.layers` demands layers, and a run without
one of them does not start.

## Run measurements

The graph run result and terminal event include `metrics` from a monotonic
client clock: `run_elapsed_ms` and ordered `model_requests` with
`client_request_elapsed_ms`, outcome, model/provider attribution and validated
per-response token counts. The sample list is bounded; `coverage: "partial"`
means some observed requests were omitted. Failed requests have no invented
token counts. These measurements are emitted through the host event sink for
shared backend consumption; Meristem stores no session totals.

Run time includes planning, tools and retries. Client request time includes
transport and provider waiting. Neither is provider generation time, and neither
is used to derive generation TPS. Provider queue wait, generation duration and
TTFT are absent unless a future adapter measures and identifies them explicitly.

## Received dependency plans

A host can pass a `RunPlan` with `dependency_plan=DependencyPlan(...)` to the same
`run` or `iterate_run` entry point. Do not also set serial `steps`.
`DependencyPlan` contains ordered `RunTask(task_id, prompt, depends_on)` values,
an `output_task_id`, a `max_concurrency` task cap and an optional `plan_id`.
The host gets the plan from Medulla and admits it through Arbora. Meristem does not turn
free text into a plan or authorize a task.

A completed task frees a slot at once. A dependent task can start while an
unrelated task still runs. Every prerequisite must succeed. Each task gets a
fresh history with only its direct dependency outputs. The output task must
be the sole sink. Failed or stopped plans never return a partial child answer
as a completed parent result.

The trusted host can pass prior measured consumption as `RunPlan.initial_usage`
(a `pydantic_ai.usage.RunUsage`) and `initial_elapsed_seconds`. Both default to
zero. Keep `RunBudget` at its original bounds; do not subtract this usage in
the host or add it to the Meristem result again. Meristem snapshots the reported request,
tool and token counters. It includes them once in terminal aggregate usage.
It subtracts the elapsed time once from the execution deadline. Exhausted initial
model bounds stop before model binding or child dispatch. Prior tool usage above
the tool limit also stops. At the exact tool limit, model-only answers remain
allowed, but additional tools do not. Invalid counters or time
fail closed. Model proposals, request metadata and scaffold updates cannot
set this host-only input. Unreported token usage remains zero, not an estimate.

If measured host work fails before a plan can return, the decision provider can
raise `RunPlanFailure(error, initial_usage=usage, initial_elapsed_seconds=elapsed)`.
Meristem validates the same inputs and includes the counters once in the terminal
event and result. It preserves the original failure or cancellation, without
dispatching work or replacing a budget. Do not wrap a provider failure without
a reported usage ledger or add these counters again in the host.

`run()` returns a failed `RunResult`. `AgentRunExecutor.execute_agent()` raises
`RunFailed`, a `RuntimeError` subclass with the same error message. Its immutable
`result` snapshot retains that aggregate receipt, with `run_id` and `usage`
properties. The allowed host facade `meristem.runtime` lazily re-exports
the same run executor, plans, tasks, bounds, stop rule and failure types.
Hosts must check the exception type and expected run identity
before copying these counters. Keep the outcome failed; do not publish a
partial answer or add the counters again. Successful and stopped returns,
cancellation, and empty unreported ledgers keep their existing behavior.

Request and tool reservations are shared across tasks and validation retries.
A host writes each limit; `None` is no limit, and a limit that is left out is refused
by its name. `own_budget` holds the values of the own configuration: fifty tool calls.
Token limits use reported usage, including fallback attempts. In-flight token
use is not known in advance. `RunBudget.max_concurrent_requests` also caps
model requests (own configuration: four); the task cap can be lower. On cancellation,
Meristem drains child coroutines before invoking host-scope exit. Hosts own the
cancellation safety of their asynchronous scope exits; repeated cancellation
can interrupt that host cleanup. Host tools also own external work that cannot
stop with their coroutine. No elapsed cleanup bound is promised for handlers
that do not cooperate.

`RLMConfig.max_concurrent_requests` and `tool_calls_limit` bound recursive
model calls and tool fan-out (own configuration: four and fifty). A parent releases its
model-request slot before waiting for a child, including at capacity one.
The parent model still chooses its next tool batch after the current batch
returns. That model-choice boundary is not a declared dependency DAG.

Public lifecycle events have a per-run `sequence` and stable `event_id`.
Task events carry `task_id`, `parent_run_id`, `plan_id` and `depends_on`.
They report execution state, not private model reasoning. Arbora owns their
safe replay projection and access checks.

A DAG driver owns the deadline after setup, using the same absolute deadline.
A paused event reader cannot delay task dispatch or timeout cleanup. Consumers
must finish or close the iterator. Pausing can delay the parent terminal event
and host-scope release, even after all task work has stopped. Request handlers
finish asynchronous cleanup before cancellation returns, including nested runs.

## Develop

```bash
uv sync --group dev
uv run ruff check . && uv run ruff format --check .
uv run mypy meristem
uv run pytest -q
```

## License

MIT, see [LICENSE](LICENSE).
