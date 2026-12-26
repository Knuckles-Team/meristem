"""The agent run loop: apply a received run plan with pydantic-ai.

The loop takes a :class:`RunPlan` from the host decision provider (or the
documented fallback in :func:`default_run_plan`), binds the model and tools
through ``host_ports``, runs serial steps on one history or applies a received
dependency DAG with bounded rolling slots, enforces the received limits, and
emits public transitions to the host run event sink. It chooses and stores
nothing.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import uuid
from collections.abc import AsyncGenerator, AsyncIterable, Awaitable, Callable, Mapping
from contextlib import aclosing, nullcontext
from dataclasses import replace
from functools import partial
from typing import Any

from pydantic_ai import Agent, BinaryContent, RunContext
from pydantic_ai.exceptions import UsageLimitExceeded
from pydantic_ai.messages import AgentStreamEvent
from pydantic_ai.usage import UsageLimits

from meristem import host_ports
from meristem.core.alternatives import Ways
from meristem.core.fault_codes import FAULT_KINDS
from meristem.harness.champion import ChampionApplied, champion_on_start
from meristem.harness.conversation_history import (
    decode_completed_history,
    read_run_history,
    trim_history,
)
from meristem.harness.default_consumers import TOOL_ACTION_GUARD, bind_default_consumers
from meristem.harness.engine_step import with_assistant_profile
from meristem.harness.held_item import held_output_block
from meristem.harness.knowledge_tools import bind_knowledge_tools
from meristem.harness.large_answers import LargeAnswers
from meristem.harness.opening import OPENING_WAYS, keep_run, missing_ports, open_run
from meristem.harness.plan_runtime import PlanScaffold
from meristem.harness.program_calls import InsideCount, OpenPrograms
from meristem.harness.program_notes import ProgramNotes
from meristem.harness.program_reuse import REUSE, report_reuse, reuse_program
from meristem.harness.program_tool import Show, program_tool
from meristem.harness.refused_calls import RefusedCalls
from meristem.harness.repeated_calls import RepeatedCalls
from meristem.harness.run_lifecycle import RunLifecycle
from meristem.harness.study_intake import STUDY_SOURCE_KINDS, admit_study_sources
from meristem.host_ports import CallParked
from meristem.runtime.program_pool import workers_of

from .agent_steps import step_way
from .budget import LiveSharedBudget, SharedBudget, initial_run_usage
from .checkpoint import RunCheckpoint
from .child_public_records import child_records_for
from .dependency import (
    guard_tool_caller,
    iterate_dependency_plan,
    received_plan_items,
    validate_dependency_plan,
)
from .live_events import CallsInside, run_step
from .media import MediaAdmission, apply_policy, reserve_images, resolve_refs
from .metrics import MeasuredModel, RunMetrics
from .own_settings import default_run_plan
from .run_clock import (
    ClockedModel,
    ClockedTools,
    RunClock,
    RunOverdue,
    Spent,
    ToolWork,
    Wait,
    place_of,
)
from .state import (
    GraphDeps,
    GraphState,
    RunEvent,
    RunFailed,
    RunPlan,
    RunPlanFailure,
    RunPlanUnavailable,
    RunRequest,
    RunResult,
    RunStatus,
    _result_from_dict,
    has_tools,
    settings_source,
    transition,
)
from .text_only import (
    TextOnlyModel,
    TextOnlyResponseFence,
    no_host_scope,
    validate_text_plan,
)

ModelStreamObserver = Callable[[AgentStreamEvent], Awaitable[None]]


async def resolve_plan(request: RunRequest, config: Mapping[str, Any]) -> RunPlan:
    """The host's plan for ``request``, else the documented fallback plan.

    A named plan (``metadata["run_plan"]``) is a choice, and choices belong to
    medulla's decision engine, reached through the host's run decision
    provider (MERISTEM-RUN-R019). Without a provider a named plan refuses:
    meristem holds no plan catalog to substitute.
    """
    provider = request.ports.run_decision_provider()
    if provider is None:
        named = request.metadata.get("run_plan")
        if named:
            raise RunPlanUnavailable(
                f"the named run plan {named!r} is a host decision: "
                "register a run decision provider"
            )
        return bind_knowledge_tools(default_run_plan(request, config), request.ports)
    plan = provider(request)
    if inspect.isawaitable(plan):
        plan = await plan
    if not isinstance(plan, RunPlan):
        raise TypeError("the run decision provider must return a RunPlan")
    return bind_knowledge_tools(plan, request.ports)


def build_agent(
    plan: RunPlan,
    run_id: str,
    *,
    scaffold: host_ports.PlanState | None = None,
    publisher: host_ports.ScaffoldPublisher | None = None,
    ports: host_ports.HostPorts | None = None,
    metrics: RunMetrics | None = None,
    shared_budget: SharedBudget | None = None,
    active_input: Any = None,
    clock: RunClock | None = None,
    show_call: Show | None = None,
    inside: InsideCount | None = None,
    notes: ProgramNotes | None = None,
) -> Agent[GraphDeps, Any]:
    """One pydantic-ai agent bound to the plan's model, instructions and tools."""
    ports = ports if ports is not None else host_ports.HostPorts()
    if plan.execution_constraint not in (None, "text-only"):
        raise ValueError("unknown received execution constraint")
    if plan.execution_constraint == "text-only":
        validate_text_plan(plan)
    # Every run but a text-only one owns a plan scaffold: current state is
    # shown, not opted into.
    programs = OpenPrograms()
    capabilities: list[Any] = (
        []
        if plan.execution_constraint == "text-only"
        else [
            LargeAnswers(
                plan.harness.tool_answer_chars,
                plan.harness.tool_history_chars,
                programs=programs,
            ),
            # Before the scaffold, which takes earlier refusals out of the history.
            RefusedCalls(programs),
            # After the large answers in this list, so that it sees them whole.
            RepeatedCalls(
                plan.harness.repeated_call_hint,
                plan.harness.repeated_call_end,
                programs,
            ),
        ]
    )
    if plan.execution_constraint != "text-only" and plan.harness.own_tools:
        capabilities.append(
            PlanScaffold(
                scaffold if scaffold is not None else host_ports.PlanState(),
                publisher,
            )
        )
    if shared_budget is not None:
        capabilities.append(shared_budget)
    if active_input is not None:
        capabilities.append(active_input)
    model = (
        ports.resolve_model(plan.model) if isinstance(plan.model, str) else plan.model
    )
    # The time of a request is measured from its place on.
    model, place = place_of(model) if clock is not None else (model, None)
    if plan.execution_constraint == "text-only":
        deadline = None if clock is None else clock.deadline
        model = TextOnlyModel(model, plan, deadline=deadline)
        capabilities.append(TextOnlyResponseFence(model))
    if metrics is not None:
        model = MeasuredModel(model, metrics)
    if clock is not None:
        model = ClockedModel(model, clock, place)
        capabilities.append(ClockedTools(clock, programs))
    toolsets = list(plan.toolsets)
    if plan.harness.client_tools:
        from meristem.harness.client_capabilities import ClientCapabilityToolset

        toolsets.append(
            ClientCapabilityToolset(
                plan.client_transport,
                plan.harness.client_tools,
                limits=plan.harness.client_tool_limits,
                run_id=run_id,
                ports=ports,
                person_wait=(
                    nullcontext
                    if clock is None
                    else partial(clock.waiting, Wait.PERSON)
                ),
            )
        )
    if plan.harness.coding is not None:
        from meristem.harness.coding_toolset import CodingToolset

        toolsets.append(CodingToolset(plan.harness.coding, run_id=run_id, ports=ports))
    if plan.tool_names:
        toolsets.append(
            ports.build_native_toolset(
                list(plan.tool_names), toolset_id=f"run-{run_id}"
            )
        )
    if toolsets:
        capabilities += program_tool(
            plan.harness.program,
            workers_of(ports),
            programs,
            InsideCount() if inside is None else inside,
            show=show_call,
            call_effect=ports.call_effect,
            more_changes=ports.more_changes,
            waits=nullcontext if clock is None else clock.waiting,
            notes=notes,
        )
    output_type: Any = dict[str, Any] if plan.harness.response_format == "json" else str
    return Agent(
        model,
        capabilities=capabilities,
        output_type=output_type,
        instructions=plan.instructions or None,
        deps_type=GraphDeps,
        toolsets=toolsets or None,
        retries=plan.harness.retries,
        model_settings=dict(plan.harness.model_settings) or None,  # type: ignore[arg-type]
    )


def _limits(plan: RunPlan) -> UsageLimits:
    limits = UsageLimits(
        request_limit=plan.budget.request_limit,
        tool_calls_limit=plan.budget.tool_calls_limit,
        total_tokens_limit=plan.budget.total_tokens_limit,
    )
    return limits


def _text(output: Any) -> str:
    return output if isinstance(output, str) else json.dumps(output, sort_keys=True)


def _event(
    state: GraphState,
    kind: str,
    *,
    ports: host_ports.HostPorts,
    publish: bool = True,
    **fields: Any,
) -> dict[str, Any]:
    state.event_sequence += 1
    event = {
        "type": kind,
        "run_id": state.run_id,
        "step": state.step,
        **fields,
        "sequence": state.event_sequence,
        "event_id": uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"meristem:run:{state.run_id}:event:{state.event_sequence}",
        ).hex,
    }
    if state.event_log is not None:
        state.event_log.append(event)
    if publish:
        ports.emit_run_event(event)
    return event


def _attachment_input(request: RunRequest, plan: RunPlan) -> MediaAdmission:
    """Enforce the received model input grant and limits without widening them."""
    if not request.attachments:
        return MediaAdmission()
    for limit in (plan.budget.max_attachments, plan.budget.max_attachment_bytes):
        if type(limit) is not int or limit < 0:
            raise ValueError("invalid attachment budget")
    if len(request.attachments) > plan.budget.max_attachments:
        raise ValueError("attachment count exceeds the run budget")
    total = 0
    content: list[str | BinaryContent] = []
    for part in request.attachments:
        if not isinstance(part, BinaryContent) or not isinstance(part.data, bytes):
            raise ValueError("attachments must be inline binary content")
        if (
            part.media_type not in plan.input_media_types
            and not part.media_type.startswith("image/")
        ):
            raise ValueError("attachment media type is not admitted for this model")
        if part.media_type not in (
            "text/plain",
            "image/png",
            "image/jpeg",
            "image/webp",
        ):
            raise ValueError("unsupported attachment media type")
        total += len(part.data)
        if not part.data or total > plan.budget.max_attachment_bytes:
            raise ValueError("attachment bytes exceed the run budget or are empty")
        content.append(
            part.data.decode("utf-8") if part.media_type == "text/plain" else part
        )
    admission = apply_policy(content, plan)
    reserve_images(admission, plan)
    return admission


async def iterate_run(
    request: RunRequest,
    config: Mapping[str, Any] | None = None,
    *,
    plan: RunPlan | None = None,
    stream_observer: ModelStreamObserver | None = None,
    shared_execution: LiveSharedBudget | None = None,
) -> AsyncGenerator[dict[str, Any]]:
    """Run ``request`` step by step, yielding each event.

    Events: ``run_started``, one ``node_transition`` per step, then exactly
    one terminal ``graph_complete`` (completed or stopped) or ``error``. The
    terminal event carries ``result`` (a :class:`RunResult` as a dict).

    ``stream_observer`` is trusted host plumbing, not a public transcript. It
    receives native events (including private thinking/tool content) inline,
    under the same deadline. Only ordinary sequential plans support it.
    """

    async def observe(
        _ctx: RunContext[GraphDeps], events: AsyncIterable[AgentStreamEvent]
    ) -> None:
        assert stream_observer is not None
        async for event in events:
            try:
                with clock.task():
                    await stream_observer(event)
            except Exception:
                raise RuntimeError("model stream observer failed") from None

    restricted = plan is not None and plan.execution_constraint == "text-only"

    def emit(state: GraphState, kind: str, **fields: Any) -> dict[str, Any]:
        return _event(
            state, kind, ports=request.ports, publish=not restricted, **fields
        )

    cfg = dict(config or {})
    profiled = with_assistant_profile(
        request.ports.engine_decision_port(), request.metadata
    )
    if profiled is not request.ports.engine_decision_port():
        # The run's decide requests carry the received assistant profile ref.
        request = replace(
            request, ports=replace(request.ports, engine_decision=profiled)
        )
    state = GraphState(run_id=request.run_id, query=request.task, mode=request.mode)
    lifecycle: RunLifecycle | None = None
    restore_search_state = None
    checkpoint: RunCheckpoint | None = None
    try:
        if shared_execution is not None and plan is None:
            raise ValueError("shared execution requires an explicit received plan")
        supplied_usage = None
        if plan is not None:
            supplied_usage = initial_run_usage(plan)
            if supplied_usage.has_values() or plan.initial_elapsed_seconds:
                state.add_usage(supplied_usage)
        if restricted:
            assert plan is not None
            validate_text_plan(plan)
            if (
                request.attachments
                or request.context
                or request.metadata
                or request.allowed_tools not in (None, ())
                or request.task != plan.steps[0]
            ):
                raise ValueError("text-only request cannot inherit context")
        # Read the existing prior-turn selection before planning.  If the
        # bound current-run transaction restores content, that content replaces
        # this history; the selection port still owns current-run precedence.
        content = None if restricted else await read_run_history(request.ports, request)
        history = (
            decode_completed_history(content, run_id=state.run_id)
            if content is not None
            else []
        )
        try:
            run_plan = plan or await resolve_plan(request, cfg)
        except RunPlanFailure as failure:
            # A trusted provider can report measured work even when no plan
            # was admitted. It grants no execution and cannot replace limits.
            state.add_usage(initial_run_usage(failure))
            if isinstance(failure.error, (asyncio.CancelledError, GeneratorExit)):
                state.status = transition(state.status, RunEvent.CANCEL)
                emit(
                    state,
                    "run_cancelled",
                    status=state.status.value,
                    result=_result(state),
                )
            raise failure.error from failure.error.__cause__
        if stream_observer is not None and (
            run_plan.dependency_plan is not None
            or run_plan.execution_constraint is not None
        ):
            raise ValueError("model streaming requires an ordinary sequential plan")
        if run_plan.execution_constraint is not None and not restricted:
            raise ValueError("restricted execution needs an explicit received plan")
        initial_usage = (
            supplied_usage
            if supplied_usage is not None
            else initial_run_usage(run_plan)
        )
        has_initial_usage = initial_usage.has_values() or bool(
            run_plan.initial_elapsed_seconds
        )
        if has_initial_usage and supplied_usage is None:
            state.add_usage(initial_usage)
        if shared_execution is not None:
            if not isinstance(shared_execution, LiveSharedBudget):
                raise TypeError("shared execution budget is invalid")
            if has_initial_usage or restricted:
                raise ValueError(
                    "shared execution cannot restore usage or use restricted execution"
                )
        if history and run_plan.dependency_plan is not None:
            raise ValueError("dependency-plan conversation history is unavailable")
        tool_caller = request.ports.tool_caller()
        decision_port = request.ports.decision_port()
        state.ways = _ways(request.ports, run_plan)
        approval_waiter = request.ports.approval_waiter()
        agent_steps = request.ports.agent_step_runner()
        validate_dependency_plan(
            run_plan,
            tool_caller=tool_caller,
            decision_port=decision_port,
            approval_waiter=approval_waiter,
            agent_steps=agent_steps,
        )
        graph_sources = [
            source
            for source in run_plan.study_sources
            if isinstance(source, Mapping) and source.get("kind") in STUDY_SOURCE_KINDS
        ]
        if graph_sources:
            await admit_study_sources(graph_sources, request.ports.study_content)
        refs = request.metadata.get("media_refs")
        if refs and not request.attachments:
            request = replace(
                request,
                attachments=tuple(await resolve_refs(refs, request.ports)),
            )
        admission = _attachment_input(request, run_plan)
        attachments = admission.parts
        state.media_fallbacks = admission.fallbacks
        if run_plan.execution_constraint != "text-only":
            state.scaffold = host_ports.PlanState()
            if run_plan.dependency_plan is not None:
                state.scaffold.replace_received(
                    received_plan_items(run_plan.dependency_plan)
                )
        lifecycle = (
            run_plan.lifecycle
            if run_plan.lifecycle is not None
            else RunLifecycle(run_plan.harness.consumers)
        )
        champion = None
        if run_plan.lifecycle is None and lifecycle.enabled("champion_skill"):
            champion = ChampionApplied()
            lifecycle.add("champion_skill", "on_start", champion_on_start(champion))
        if lifecycle.enabled(TOOL_ACTION_GUARD) and tool_caller is not None:
            tool_caller = guard_tool_caller(
                tool_caller,
                confirm=request.ports.confirm,
                state=state,
                tool_classes=(run_plan.harness.action_space or {}).get(
                    "tool_classes", {}
                ),
            )
        state.finish_gate = lifecycle.before_finish
        if lifecycle.enabled("step_usage"):
            state.metrics.bind_usage(
                state.pending_usage.append, run_id=request.run_id, ways=state.ways
            )
        if run_plan.lifecycle is None:
            restore_search_state = bind_default_consumers(lifecycle, request, state)
        await lifecycle.on_start(request, run_plan)
        if champion is not None and champion.instructions is not None:
            run_plan = replace(run_plan, instructions=champion.instructions)
    except Exception as exc:  # noqa: BLE001 - a failed plan is a failed run
        state.status = transition(state.status, RunEvent.FAIL)
        state.error = f"{type(exc).__name__}: {exc}"
        if lifecycle is not None:
            await lifecycle.on_end(state)
        yield emit(state, "error", error=state.error, result=_result(state))
        return
    assert lifecycle is not None
    deps = GraphDeps(state=state, plan=run_plan, config=cfg)
    limits = _limits(run_plan)
    steps = run_plan.steps[: max(run_plan.stop.max_steps, 0)]
    try:
        async with request.ports.run_checkpoint_scope(
            request, run_plan
        ) as checkpoint_port:
            if checkpoint_port is not None and shared_execution is not None:
                raise ValueError("shared execution cannot use a durable checkpoint")
            checkpoint = (
                RunCheckpoint(checkpoint_port, state, run_plan, attachments)
                if checkpoint_port is not None
                else None
            )
            if shared_execution is not None:
                # The shared authority admits the received plan; the run
                # enters Running first, so a breach stops it (RE6) instead
                # of leaving it Pending.
                if state.status is RunStatus.PENDING:
                    state.status = transition(
                        state.status, RunEvent.START, {"plan_received": True}
                    )
                shared_execution.require(run_plan.budget)
            if checkpoint is not None:
                checkpoint.before_restored_content = restore_search_state
                checkpoint.media_resolver = request.ports.media_resolver
                await checkpoint.restore()
                if checkpoint.restored:
                    # A current-run snapshot is authoritative.  It carries
                    # cumulative usage and elapsed time; plan-provided
                    # initial counters must not be charged a second time.
                    initial_usage = checkpoint.usage()
                    has_initial_usage = True
                    history = list(checkpoint.history)
                    if run_plan.dependency_plan is not None:
                        history = []
                elif run_plan.dependency_plan is None:
                    # Preserve an authorized prior-turn history if this
                    # transaction is new and only the current snapshot is
                    # absent; a later restart must retain the same messages.
                    checkpoint.history = list(history)
            # A restored serial run whose admitted steps are all completed
            # carries the run's result already: its finish is the terminal
            # block's transition, not a model call or a budget charge.
            restored_done = (
                checkpoint is not None
                and checkpoint.restored
                and run_plan.dependency_plan is None
                and state.step
                >= min(len(run_plan.steps), max(run_plan.stop.max_steps, 0))
            )
            if state.status is RunStatus.PENDING:
                # A resumed run re-enters Running through the same edge: the
                # plan it received is the one its checkpoint is bound to.
                state.status = transition(
                    state.status, RunEvent.START, {"plan_received": True}
                )
            shared_budget = (
                shared_execution.run_view() if shared_execution else None
            ) or (
                SharedBudget(
                    run_plan.budget,
                    max_concurrent_requests=run_plan.budget.max_concurrent_requests,
                    initial_usage=initial_usage if has_initial_usage else None,
                )
                if run_plan.dependency_plan is not None
                or has_initial_usage
                or restricted
                or checkpoint is not None
                else None
            )
            if shared_budget is not None:
                shared_budget.inside.add(
                    reads=state.inside.reads, changes=state.inside.changes
                )
                state.inside = shared_budget.inside
            if checkpoint is not None:
                assert shared_budget is not None
                counted = shared_budget

                def count_use() -> None:
                    state.usage.clear()
                    state.add_usage(counted.usage)

                checkpoint.count_use = count_use
                checkpoint.cut_off_calls = request.ports.cut_off_calls
            if has_initial_usage:
                assert shared_budget is not None
                elapsed = (
                    checkpoint.elapsed
                    if checkpoint is not None and checkpoint.restored
                    else run_plan.initial_elapsed_seconds
                )
                if state.status is RunStatus.RUNNING and not restored_done:
                    # A restored run with no admitted steps left takes no
                    # new budget and no fresh timeout.
                    shared_budget.check_initial_consumption()
                    if elapsed >= run_plan.budget.timeout_seconds:
                        raise TimeoutError
            else:
                elapsed = 0.0
            yield emit(
                state,
                "run_started",
                mode=state.mode,
                steps=len(run_plan.dependency_plan.tasks)
                if run_plan.dependency_plan is not None
                else len(run_plan.steps),
                missing_ports=[] if restricted else missing_ports(request.ports),
                settings=settings_source(request.ports),
            )
            for attached in admission.attached:
                yield emit(state, "media_attached", **attached)
            if admission.fallbacks:
                yield emit(state, "media_fallback", count=admission.fallbacks)
            # A terminal checkpoint - or a restored serial run with no
            # admitted steps left - is already the run's result.  Do not
            # rebuild a model or bind tool effects on restore.
            if (
                checkpoint is not None
                and checkpoint.restored
                and (state.status.is_terminal or restored_done)
            ):
                pass
            else:
                async with (
                    no_host_scope()
                    if restricted
                    else request.ports.authority_keepalive_scope()
                ):
                    scope_deadline = (
                        asyncio.get_running_loop().time()
                        + run_plan.budget.timeout_seconds
                        - elapsed
                    )
                    if shared_execution is not None:
                        scope_deadline = min(scope_deadline, shared_execution.deadline)
                    clock = RunClock(
                        shared_execution.clock if shared_execution else None,
                        request.outer,
                        request.ports.tool_scope,
                        max_held_s=run_plan.budget.max_held_seconds,
                        max_open_s=run_plan.budget.max_open_seconds,
                        spent=checkpoint.spent
                        if checkpoint is not None and checkpoint.restored
                        else Spent(open_s=elapsed),
                    )
                    if checkpoint is not None:
                        checkpoint.clock = clock
                    timeout_scope = (
                        asyncio.timeout_at(scope_deadline)
                        if shared_execution is not None
                        else asyncio.timeout(run_plan.budget.timeout_seconds - elapsed)
                    )
                    async with clock.limited(
                        timeout_scope,
                        within=shared_execution,
                    ) as timeout:
                        async with (
                            (
                                no_host_scope()
                                if restricted
                                else request.ports.scaffold_publication_scope(
                                    request, state.scaffold
                                )
                            ) as publisher,
                            (
                                no_host_scope()
                                if restricted
                                else request.ports.durable_run_event_scope(request)
                            ) as event_publisher,
                            (
                                no_host_scope()
                                if restricted
                                else request.ports.active_child_input_scope(request)
                            ) as input_port,
                        ):
                            child_records = child_records_for(request, event_publisher)
                            active_input = None
                            if input_port is not None:
                                if checkpoint is not None:
                                    raise ValueError(
                                        "active child input with durable checkpoint is unavailable"
                                    )
                                if run_plan.dependency_plan is not None:
                                    raise ValueError(
                                        "active child input requires one admitted run"
                                    )
                                from meristem.graph.active_input import (
                                    ActiveChildInput,
                                )

                                active_input = ActiveChildInput(
                                    input_port, state.run_id
                                )
                            if run_plan.render_receipt is not None:
                                from meristem.graph.render_receipt import (
                                    check_render_receipt,
                                )

                                # Before any model transport call: a refusal
                                # raises with a typed code and zero requests.
                                evidence = await check_render_receipt(
                                    run_plan.render_receipt, run_plan.instructions
                                )
                                yield emit(state, "render_receipt_checked", **evidence)
                            if lifecycle.enabled("program_reuse"):
                                run_plan, reuse = await reuse_program(
                                    request,
                                    run_plan,
                                    state,
                                    request.ports.engine_decision_port(),
                                    restricted=restricted,
                                    restored=checkpoint is not None
                                    and checkpoint.restored,
                                )
                                deps.plan = run_plan
                                steps = run_plan.steps[
                                    : max(run_plan.stop.max_steps, 0)
                                ]
                                reuse_events: list[dict[str, Any]] = []
                                await report_reuse(
                                    reuse,
                                    state,
                                    request.ports.engine_decision_port(),
                                    reuse_events.append,
                                )
                                for event in reuse_events:
                                    fields = {
                                        k: v for k, v in event.items() if k != "type"
                                    }
                                    yield emit(state, event["type"], **fields)
                            opened = run_plan
                            if not restricted:
                                opening = await open_run(
                                    request,
                                    run_plan,
                                    state.ways,
                                    restored=checkpoint is not None
                                    and bool(
                                        checkpoint.history or checkpoint.notes.steps
                                    ),
                                )
                                state.opening_text = opening.text
                                opened = opening.applied(run_plan)
                                if len(missing_ports(request.ports)) < 3:
                                    yield emit(state, "run_opened", **opening.record)
                                for kind, entry in _drain_ways(state):
                                    yield emit(state, kind, **entry)
                            agent = build_agent(
                                opened,
                                state.run_id,
                                scaffold=state.scaffold,
                                publisher=publisher,
                                ports=request.ports,
                                metrics=state.metrics,
                                shared_budget=shared_budget,
                                active_input=active_input,
                                clock=clock,
                                inside=state.inside,
                                notes=checkpoint.notes if checkpoint else None,
                                show_call=CallsInside(
                                    event_publisher, child_records, state, clock
                                ),
                            )
                            if has_tools(opened):
                                # Looked at once in the life of the host.
                                with clock.waiting():
                                    await workers_of(request.ports).require(
                                        opened.harness.program.layers
                                    )
                            if run_plan.dependency_plan is not None:
                                assert shared_budget is not None
                                # Setup uses this same absolute deadline. Once
                                # setup finishes, the driver owns it, not the
                                # paused viewer.
                                deadline = clock.hand_over(timeout)
                                with clock.waiting(Wait.TASKS):
                                    async with aclosing(
                                        iterate_dependency_plan(
                                            agent,
                                            run_plan,
                                            state,
                                            cfg,
                                            attachments,
                                            shared_budget,
                                            emit,
                                            deadline=deadline,
                                            clock=clock,
                                            tool_caller=tool_caller,
                                            decision_port=decision_port,
                                            approval_waiter=approval_waiter,
                                            agent_steps=agent_steps,
                                            step_gate=request.ports.step_gate,
                                            checkpoint=checkpoint,
                                            event_publisher=event_publisher,
                                            child_records=child_records,
                                            scaffold_publisher=publisher,
                                        )
                                    ) as execution:
                                        async for event in execution:
                                            yield event
                            for index, prompt in enumerate(steps):
                                if index < state.step:
                                    continue
                                state.step = index + 1
                                marker = f"step:{index}"
                                if checkpoint is not None:
                                    await checkpoint.save(
                                        "step_inflight", task_id=marker
                                    )
                                cut_off = (
                                    checkpoint is not None
                                    and marker in checkpoint.notes.steps
                                )
                                if index == 0 and state.opening_text:
                                    prompt = f"{state.opening_text}\n\n{prompt}"
                                model_input: str | list[str | BinaryContent] | None = (
                                    prompt
                                )
                                if index == 0 and attachments:
                                    model_input = [prompt, *attachments]
                                await lifecycle.before_step(state)
                                # The one place the history is sized: oldest whole
                                # turns go first, and each image that goes is
                                # recorded by digest (MERISTEM-RUN-R017.1).
                                history, dropped_media = trim_history(
                                    history,
                                    run_plan.budget.history_token_limit,
                                    run_plan.budget.image_token_cost,
                                )
                                for gone in dropped_media:
                                    yield emit(state, "media_dropped", **gone)
                                if state.compiled_context and isinstance(prompt, str):
                                    model_input = (
                                        f"{state.compiled_context}\n\n{prompt}"
                                        if not attachments or index
                                        else [
                                            f"{state.compiled_context}\n\n{prompt}",
                                            *attachments,
                                        ]
                                    )

                                if cut_off:
                                    # The programs do not run again: the model goes
                                    # on from the calls that they made.
                                    assert checkpoint is not None
                                    history = await checkpoint.notes.go_on(
                                        marker,
                                        state.run_id,
                                        request.ports.cut_off_calls,
                                    )
                                    model_input = None

                                async def after_result(result: Any) -> None:
                                    nonlocal history
                                    if shared_budget is not None:
                                        state.usage.clear()
                                        state.add_usage(shared_budget.usage)
                                    history = list(result.all_messages())
                                    if shared_budget is None:
                                        state.add_usage(result.usage)
                                    text = _text(result.output)
                                    state.outputs.append(text)
                                    if state.status is RunStatus.RUNNING:
                                        if any(
                                            marker in text
                                            for marker in run_plan.stop.stop_markers
                                        ):
                                            state.status = transition(
                                                state.status, RunEvent.STOP_REQUESTED
                                            )
                                    if checkpoint is not None:
                                        checkpoint.history = history
                                        checkpoint.complete_step(marker)
                                        await checkpoint.save("completed")

                                try:
                                    result = await run_step(
                                        agent,
                                        model_input,
                                        publisher=event_publisher,
                                        step=state.step,
                                        stream_observer=observe
                                        if stream_observer is not None
                                        else None,
                                        after_result=after_result,
                                        child_records=child_records,
                                        clock=clock,
                                        deps=deps,
                                        message_history=history,
                                        usage_limits=limits,
                                    )
                                finally:
                                    if shared_budget is not None:
                                        state.usage.clear()
                                        state.add_usage(shared_budget.usage)
                                text = _text(result.output)
                                for usage in _drain_usage(state):
                                    yield emit(state, "step_usage", **usage)
                                yield emit(state, "node_transition", output=text)
                                await lifecycle.after_step(state, result)
                                if (
                                    index == len(steps) - 1
                                    and state.status is RunStatus.RUNNING
                                ):
                                    # The last admitted step is the output step:
                                    # the run finishes now that the step's
                                    # consumer steps have run, so a consumer
                                    # refusal can still fail the run.
                                    await state.gate_finish()
                                    state.status = transition(
                                        state.status,
                                        RunEvent.FINISH,
                                        {"output_task_complete": True},
                                    )
                                if state.status.stop_reason is not None:
                                    break
    except CallParked as parked:
        if checkpoint is None:
            state.status = transition(state.status, RunEvent.FAIL)
            state.error = f"CallParked: nothing keeps this run ({parked.reference})"
            await lifecycle.on_end(state)
            yield emit(state, "error", error=state.error, result=_result(state))
            return
        # The run is not over: the host takes it up again from its checkpoint.
        yield emit(
            state,
            "run_parked",
            status=state.status.value,
            reference=parked.reference,
            result=_result(state),
        )
        return
    except UsageLimitExceeded as exc:
        if state.status is RunStatus.RUNNING:
            state.status = transition(state.status, RunEvent.STOP_BUDGET)
        state.error = f"budget: {exc}"
    except TimeoutError as exc:
        if state.status is RunStatus.RUNNING:
            state.status = transition(state.status, RunEvent.STOP_BUDGET)
        overdue = isinstance(exc, RunOverdue)
        state.error = str(exc) if overdue else "budget: run timed out"
    except (asyncio.CancelledError, GeneratorExit):
        if not state.status.is_terminal:
            state.status = transition(state.status, RunEvent.CANCEL)
            if state.status is RunStatus.CANCELLING:
                # The bound scopes have drained behind this handler.
                state.status = transition(
                    state.status, RunEvent.DRAIN_COMPLETE, {"no_active_task": True}
                )
        emit(state, "run_cancelled", status=state.status.value, result=_result(state))
        raise
    except Exception as exc:  # noqa: BLE001 - surfaced as the terminal event
        if not state.status.is_terminal:
            state.status = transition(state.status, RunEvent.FAIL)
        state.error = f"{type(exc).__name__}: {exc}"
        await lifecycle.on_end(state)
        yield emit(state, "error", error=state.error, result=_result(state))
        return
    try:
        if state.status is RunStatus.RUNNING:
            await state.gate_finish()
            state.status = transition(
                state.status, RunEvent.FINISH, {"output_task_complete": True}
            )
        # The finish may already have happened in the last step's after_result;
        # the hook fires once, on a completed run, either way.
        if state.status is RunStatus.COMPLETED:
            await lifecycle.on_success(state)
        await lifecycle.on_end(state)
    except Exception as exc:  # noqa: BLE001 - a failed lifecycle hook is a failed run
        if not state.status.is_terminal:
            state.status = transition(state.status, RunEvent.FAIL)
        state.error = f"{type(exc).__name__}: {exc}"
        yield emit(state, "error", error=state.error, result=_result(state))
        return
    if state.status is RunStatus.COMPLETED and run_plan.harness.held_output is not None:
        state.held_output = held_output_block(
            state.outputs[-1] if state.outputs else "", run_plan.harness.held_output
        )
    for usage in _drain_usage(state):
        yield emit(state, "step_usage", **usage)
    if not restricted:
        kept = await keep_run(request, state, state.ways)
        if kept is not None:
            yield emit(state, "run_remembered", **kept)
    for kind, entry in _drain_ways(state):
        yield emit(state, kind, **entry)
    yield emit(
        state, "graph_complete", status=state.status.value, result=_result(state)
    )


def _drain_usage(state: GraphState) -> list[dict[str, Any]]:
    """Take the step-usage facts recorded since the last flush (R003.1)."""
    taken, state.pending_usage = state.pending_usage, []
    return [{k: v for k, v in event.items() if k != "type"} for event in taken]


def _ways(ports: host_ports.HostPorts, plan: RunPlan) -> Ways:
    """The declared alternatives of the run: harness, host and plan (R040)."""
    host = ports.alternatives
    graph = plan.dependency_plan
    steps = (
        step_way(task.task_id, dependency)
        for task in (graph.tasks if graph is not None else ())
        if task.starts_after == "end"
        for dependency in task.depends_on
    )
    received = (*plan.alternatives, *steps)
    if host is None:
        ways = Ways.of((*OPENING_WAYS, REUSE, *received))
    else:
        ways = Ways.of(
            (*OPENING_WAYS, REUSE, *host.declared(), *received),
            kinds={**host.fault_kinds(), **FAULT_KINDS},
            withdrawn=host.withdrawn,
            counted=host.counted,
        )
    ways.check()
    return ways


def _drain_ways(state: GraphState) -> list[tuple[str, dict[str, Any]]]:
    """Take what the run went without since the last flush, as events (R040.2)."""
    taken, state.ways.pending = state.ways.pending, []
    return [
        (entry["type"], {k: v for k, v in entry.items() if k != "type"})
        for entry in taken
    ]


def _result(state: GraphState) -> dict[str, Any]:
    return RunResult(
        run_id=state.run_id,
        output=state.outputs[-1] if state.outputs else "",
        status=state.status,
        steps=state.step,
        usage=dict(state.usage),
        error=state.error,
        metrics=state.metrics.snapshot(),
        media_fallbacks=state.media_fallbacks,
        held_output=state.held_output,
        program_calls=state.inside.fields,
        went_without=tuple(state.ways.went_without),
    ).as_dict()


async def run(
    request: RunRequest,
    config: Mapping[str, Any] | None = None,
    *,
    plan: RunPlan | None = None,
    stream_observer: ModelStreamObserver | None = None,
    shared_execution: LiveSharedBudget | None = None,
) -> RunResult:
    """Drive :func:`iterate_run` to its terminal event and return the result."""
    final: dict[str, Any] = {}
    async for event in iterate_run(
        request,
        config,
        plan=plan,
        stream_observer=stream_observer,
        shared_execution=shared_execution,
    ):
        final = event
    return _result_from_dict(final["result"])


class AgentRunExecutor:
    """The agent-execution port arbora composes into its control plane.

    ``execute_agent`` reads the fields of arbora's typed execution request
    (duck-typed, so the harness does not import arbora) and returns a
    :class:`RunResult`; arbora maps it onto its own result type. A failed
    result raises :class:`RunFailed` with the same aggregate receipt.
    """

    def __init__(
        self,
        config: Mapping[str, Any] | None = None,
        *,
        ports: host_ports.HostPorts | None = None,
    ) -> None:
        self._config = dict(config or {})
        self._ports = ports if ports is not None else host_ports.HostPorts()

    async def execute_text_only(
        self, request: RunRequest, *, plan: RunPlan
    ) -> RunResult:
        """Apply an explicit constrained plan without inherited host authority.

        This creates no anonymous caller, admission or durable result. The host
        must supply those boundaries and its configured admission limits.
        The host owns the supplied client and closes it only after this call
        and cancellation drain finish. Cancellation returns no usage receipt;
        retain the full reservation when the outcome is unknown.
        """
        validate_text_plan(plan)
        if type(request) is not RunRequest:
            raise TypeError("text-only execution requires the public run request")
        return await run(request, self._config, plan=plan)

    async def execute_agent(
        self,
        request: Any,
        *,
        session: Any = None,
        stream_observer: ModelStreamObserver | None = None,
        shared_execution: LiveSharedBudget | None = None,
        plan: RunPlan | None = None,
        outer: ToolWork | None = None,
    ) -> RunResult:
        """Run a request using trusted, per-call host capabilities.

        ``outer`` is the tool of another run that started this one.
        """
        run_request = RunRequest(
            task=str(request.task),
            agent_name=str(getattr(request, "agent_name", "") or ""),
            run_id=getattr(request, "run_id", None) or RunRequest(task="").run_id,
            context=getattr(request, "context", None),
            allowed_tools=getattr(request, "allowed_tools", None),
            max_steps=getattr(request, "max_steps", None),
            budget_tokens=getattr(request, "budget_tokens", None),
            response_format=getattr(request, "response_format", "text"),
            metadata={"session": session} if session is not None else {},
            attachments=tuple(getattr(request, "attachments", ())),
            ports=self._ports,
            outer=outer,
        )
        result = await run(
            run_request,
            self._config,
            plan=plan,
            stream_observer=stream_observer,
            shared_execution=shared_execution,
        )
        if result.status is RunStatus.FAILED:
            raise RunFailed(result)
        return result


__all__ = [
    "AgentRunExecutor",
    "build_agent",
    "iterate_run",
    "resolve_plan",
    "run",
]
