"""Bounded checkpoint codec for host-owned run transactions.

The harness owns no checkpoint store.  This module validates the host payload,
keeps transient restore state, and asks the bound host port to publish a
canonical snapshot before a model or tool effect and before its completion is
made visible to the run event stream.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import asdict
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from pydantic_ai import BinaryContent
from pydantic_ai.messages import ModelMessagesTypeAdapter, ModelResponse
from pydantic_ai.usage import RunUsage

from meristem.core.alternatives import AlternativeNotAllowed, declaration
from meristem.harness.program_calls import InsideCount
from meristem.harness.program_notes import ProgramNotes, StepNotes
from meristem.host_ports import CutOffCalls, RunCheckpointPort

from .agent_steps import pin_fields
from .media import descriptor as media_descriptor
from .run_clock import RunClock, Spent
from .state import DependencyPlan, GraphState, RunPlan, RunStatus, TaskStatus

MAX_CHECKPOINT_BYTES = 1_048_576

#: A stored status outside the closed enum refuses restore with this code.
RUN_STATE_UNKNOWN = "RUN_STATE_UNKNOWN"


class CheckpointUnavailable(RuntimeError):
    """Checkpoint content cannot safely authorize continued execution."""

    def __init__(self, message: str, *, code: str | None = None) -> None:
        super().__init__(message)
        self.code = code


class _Snapshot(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    schema_version: Literal[1] = 1
    run_id: str
    admission_identity: str
    plan_digest: str
    phase: Literal["completed", "step_inflight"]
    task_states: dict[str, TaskStatus]
    next_step: int = Field(ge=0)
    messages: list[Any]
    task_messages: dict[str, list[Any]]
    dependency_outputs: dict[str, Any]
    usage: dict[str, int]
    outputs: list[str]
    run_status: RunStatus
    elapsed_seconds: float = Field(ge=0, allow_inf_nan=False)
    #: All time in which the run was open, and the part in which it waited for a place.
    open_seconds: float = Field(default=0.0, ge=0, allow_inf_nan=False)
    place_seconds: float = Field(default=0.0, ge=0, allow_inf_nan=False)
    #: How agent steps ended, and why other steps were skipped after them.
    step_ends: dict[str, dict[str, Any]] = Field(default_factory=dict)
    #: What the programs of the run called.
    program_reads: int = Field(default=0, ge=0)
    program_changes: int = Field(default=0, ge=0)
    #: The declared alternatives that the run started with, and what it went without.
    alternatives: list[dict[str, Any]] = Field(default_factory=list)
    went_without: list[dict[str, Any]] = Field(default_factory=list)
    #: The calls of programs that did not end yet, by step, and the changes before them.
    programs: dict[str, dict[str, Any]] = Field(default_factory=dict)
    earlier_changes: list[dict[str, Any]] = Field(default_factory=list)
    #: A call waits for a person, so the run ended its work by itself.
    parked: bool = False


def _canonical(value: Any) -> str:
    try:
        return json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
    except (TypeError, ValueError) as exc:
        raise CheckpointUnavailable(
            "checkpoint content is not JSON-serializable"
        ) from exc


def _model_name(model: Any) -> str:
    value = model if isinstance(model, str) else getattr(model, "model_name", None)
    if not isinstance(value, str) or not value.strip():
        raise CheckpointUnavailable("checkpoint requires a stable model identity")
    return value


def _tool_descriptor(plan: RunPlan) -> list[dict[str, Any]]:
    graph = plan.dependency_plan
    if graph is None:
        return []
    if not isinstance(graph, DependencyPlan):
        raise CheckpointUnavailable("checkpoint dependency plan is invalid")
    tasks: list[dict[str, Any]] = []
    for task in graph.tasks:
        call = None
        if task.call is not None:
            call = {
                "server": task.call.server,
                "tool": task.call.tool,
                "arguments": task.call.arguments,
            }
        descriptor: dict[str, Any] = {
            "task_id": task.task_id,
            "prompt": task.prompt,
            "depends_on": list(task.depends_on),
            "call": call,
        }
        if task.agent is not None:
            descriptor["agent"] = pin_fields(task.agent)
        if task.start_rank is not None:
            descriptor["start_rank"] = task.start_rank
        if task.starts_after != "success":
            descriptor["starts_after"] = task.starts_after
        tasks.append(descriptor)
    return tasks


def _attachment_descriptor(attachments: list[Any]) -> list[dict[str, Any]]:
    descriptor: list[dict[str, Any]] = []
    for part in attachments:
        if isinstance(part, str):
            raw = part.encode("utf-8")
            media_type = "text/plain"
        elif isinstance(part, BinaryContent) and isinstance(part.data, bytes):
            raw = part.data
            media_type = part.media_type
        else:
            raise CheckpointUnavailable(
                "checkpoint attachment representation is invalid"
            )
        descriptor.append(media_descriptor(raw, media_type))
    return descriptor


def _plan_digest(plan: RunPlan, attachments: list[Any] | None = None) -> str:
    """Digest the immutable received execution binding, never host secrets."""
    if plan.toolsets or plan.harness.client_tools or plan.client_transport is not None:
        raise CheckpointUnavailable(
            "checkpoint requires native tool grants and no client state"
        )
    descriptor = {
        "model": _model_name(plan.model),
        "execution_constraint": plan.execution_constraint,
        "instructions": plan.instructions,
        "steps": list(plan.steps),
        "tool_names": list(plan.tool_names),
        "dependency_plan": {
            "plan_id": plan.dependency_plan.plan_id,
            "output_task_id": plan.dependency_plan.output_task_id,
            "max_concurrency": plan.dependency_plan.max_concurrency,
            "tasks": _tool_descriptor(plan),
        }
        if plan.dependency_plan is not None
        else None,
        "budget": asdict(plan.budget),
        "stop": asdict(plan.stop),
        "harness": {
            "retries": plan.harness.retries,
            "response_format": plan.harness.response_format,
            "model_settings": dict(plan.harness.model_settings),
        },
        "input_media_types": list(plan.input_media_types),
        **(
            {"alternatives": [one.fields() for one in plan.alternatives]}
            if plan.alternatives
            else {}
        ),
        "attachments": _attachment_descriptor(attachments or []),
    }
    return hashlib.sha256(_canonical(descriptor).encode("utf-8")).hexdigest()


def _usage_values(usage: dict[str, int]) -> dict[str, int]:
    expected = {
        "requests",
        "tool_calls",
        "input_tokens",
        "output_tokens",
        "total_tokens",
    }
    if set(usage) != expected or any(
        type(value) is not int or value < 0 for value in usage.values()
    ):
        raise CheckpointUnavailable("checkpoint usage is invalid")
    if usage["total_tokens"] != usage["input_tokens"] + usage["output_tokens"]:
        raise CheckpointUnavailable("checkpoint token accounting differs")
    return dict(usage)


DIGEST_KEY = "meristem_digest"


def _strip_media(value: Any) -> Any:
    """Replace each binary part's bytes with its digest; a checkpoint holds none."""
    if isinstance(value, list):
        return [_strip_media(item) for item in value]
    if not isinstance(value, dict):
        return value
    if value.get("kind") == "binary" and isinstance(value.get("data"), str):
        raw = base64.b64decode(value["data"])
        meta = dict(value.get("vendor_metadata") or {})
        meta[DIGEST_KEY] = hashlib.sha256(raw).hexdigest()
        return {**value, "data": "", "vendor_metadata": meta}
    return {key: _strip_media(item) for key, item in value.items()}


async def _restore_media(value: Any, resolver: Any) -> Any:
    """Resolve each stripped binary part by digest; refuse ``media_unavailable``."""
    if isinstance(value, list):
        return [await _restore_media(item, resolver) for item in value]
    if not isinstance(value, dict):
        return value
    meta = value.get("vendor_metadata")
    if value.get("kind") == "binary" and isinstance(meta, dict) and DIGEST_KEY in meta:
        digest = str(meta[DIGEST_KEY])
        raw = await resolver(digest) if resolver is not None else None
        if not isinstance(raw, bytes) or hashlib.sha256(raw).hexdigest() != digest:
            raise CheckpointUnavailable("media_unavailable")
        meta = {k: v for k, v in meta.items() if k != DIGEST_KEY}
        return {
            **value,
            "data": base64.b64encode(raw).decode(),
            "vendor_metadata": meta or None,
        }
    return {key: await _restore_media(item, resolver) for key, item in value.items()}


def _messages(value: Any) -> list[Any]:
    try:
        return ModelMessagesTypeAdapter.validate_python(value)
    except ValidationError as exc:
        raise CheckpointUnavailable("checkpoint message history is invalid") from exc


class RunCheckpoint:
    """Transient codec state; durability and fencing stay with the host port."""

    def __init__(
        self,
        port: RunCheckpointPort,
        state: GraphState,
        plan: RunPlan,
        attachments: list[Any] | None = None,
    ) -> None:
        self.port, self.state, self.plan = port, state, plan
        self.digest = _plan_digest(plan, attachments)
        self.history: list[Any] = []
        self.task_histories: dict[str, list[Any]] = {}
        self.task_states: dict[str, TaskStatus] = {}
        self.dependency_outputs: dict[str, Any] = {}
        self.step_ends: dict[str, dict[str, Any]] = {}
        #: Agent steps that were at work when the run stopped; the host still has them.
        self.resumed_agents: frozenset[str] = frozenset()
        #: What the programs of the run called; saved around each change.
        self.notes = ProgramNotes(self.save_inside)
        #: Brings the use of the run up to date before a save inside of a step.
        self.count_use: Callable[[], None] = lambda: None
        self._saving = asyncio.Lock()
        self.cut_off_calls: CutOffCalls | None = None
        self.elapsed = 0.0
        self.spent = Spent()
        #: Says how long the run only waited; the executor sets it at the start.
        self.clock: RunClock | None = None
        self.started = time.monotonic()
        self.restored = False
        self.media_resolver: Callable[[str], Awaitable[bytes | None]] | None = None
        self.before_restored_content: Callable[[], Awaitable[None]] | None = None
        identity = getattr(port, "admission_identity", None)
        if not isinstance(identity, str) or not identity.strip():
            raise CheckpointUnavailable("checkpoint admission identity is unavailable")

    @property
    def admission_identity(self) -> str:
        return self.port.admission_identity

    @property
    def completed_tasks(self) -> set[str]:
        """The view of the task map: the tasks that reached ``Done``."""
        return {
            key for key, state in self.task_states.items() if state is TaskStatus.DONE
        }

    @property
    def inflight_tasks(self) -> set[str]:
        """The view of the task map: the tasks still ``Active``."""
        return {
            key for key, state in self.task_states.items() if state is TaskStatus.ACTIVE
        }

    def _stored_run_status(self, stored: Any) -> None:
        """Refuse a stored run status outside the closed enum, by its code."""
        if not isinstance(stored, str) or stored not in {
            state.value for state in RunStatus
        }:
            raise CheckpointUnavailable(
                "stored run state is unknown", code=RUN_STATE_UNKNOWN
            )

    def _stored_task_states(self, stored: Any) -> None:
        """Refuse a stored task state outside the closed enum, by its code."""
        if not isinstance(stored, dict) or not all(
            isinstance(key, str)
            and isinstance(value, str)
            and value in {state.value for state in TaskStatus}
            for key, value in stored.items()
        ):
            raise CheckpointUnavailable(
                "stored task state is unknown", code=RUN_STATE_UNKNOWN
            )

    async def restore(self) -> None:
        raw = await self.port.restore()
        if raw is None:
            return
        if (
            not isinstance(raw, str)
            or not raw
            or len(raw.encode("utf-8")) > MAX_CHECKPOINT_BYTES
        ):
            raise CheckpointUnavailable("checkpoint content is invalid")
        try:
            stored = json.loads(raw)
        except ValueError as exc:
            raise CheckpointUnavailable("checkpoint content is invalid") from exc
        if not isinstance(stored, dict):
            raise CheckpointUnavailable("checkpoint content is invalid")
        self._stored_run_status(stored.get("run_status"))
        self._stored_task_states(stored.get("task_states"))
        try:
            saved = _Snapshot.model_validate_json(raw)
        except (ValidationError, ValueError) as exc:
            raise CheckpointUnavailable("checkpoint content is invalid") from exc
        if (saved.run_id, saved.admission_identity, saved.plan_digest) != (
            self.state.run_id,
            self.admission_identity,
            self.digest,
        ):
            raise CheckpointUnavailable("checkpoint run or plan binding differs")
        resumed = self._active_agents(saved)
        if resumed is None:
            raise CheckpointUnavailable("interrupted step has uncertain effects")
        _usage_values(saved.usage)
        # Validate structured child outputs with the same finite JSON codec
        # used on publication; an opaque host object cannot authorize replay.
        try:
            _canonical(saved.dependency_outputs)
        except CheckpointUnavailable:
            raise CheckpointUnavailable(
                "checkpoint dependency outputs are invalid"
            ) from None
        self._validate_shape(saved)
        if self.before_restored_content is not None:
            # Search state first: a compacted summary stays unused until the
            # engine's four digests match (R034.2).
            await self.before_restored_content()
        saved.messages = await _restore_media(saved.messages, self.media_resolver)
        saved.task_messages = {
            key: await _restore_media(value, self.media_resolver)
            for key, value in saved.task_messages.items()
        }
        self.history = _messages(saved.messages)
        self.task_histories = {
            key: _messages(value) for key, value in saved.task_messages.items()
        }
        self.resumed_agents = resumed
        await self._restore_notes(saved)
        self.task_states = {
            key: state for key, state in saved.task_states.items() if key not in resumed
        }
        self.dependency_outputs = dict(saved.dependency_outputs)
        self.step_ends = dict(saved.step_ends)
        self.state.step = saved.next_step
        self.state.outputs = list(saved.outputs)
        self.state.usage = dict(saved.usage)
        self.state.inside = InsideCount(saved.program_reads, saved.program_changes)
        self._restore_ways(saved)
        # The stored run state is read back exactly: no inference fills in
        # a terminal state for a run that was still running.
        self.state.status = saved.run_status
        self.elapsed = saved.elapsed_seconds
        self.spent = Spent(saved.open_seconds, saved.place_seconds)
        self.started = time.monotonic()
        self.restored = True

    def _restore_ways(self, saved: _Snapshot) -> None:
        """Keep the declarations of the start; one that is gone by now is withdrawn."""
        ways = self.state.ways
        ways.went_without = list(saved.went_without)
        if not saved.alternatives:
            return  # written before a run kept its declarations
        still, withdrawn = frozenset(ways.declared), ways.withdrawn
        try:
            kept = {one.id: one for one in map(declaration, saved.alternatives)}
        except (AlternativeNotAllowed, TypeError) as exc:
            raise CheckpointUnavailable("checkpoint alternatives are invalid") from exc
        ways.declared = kept
        ways.withdrawn = lambda: {*withdrawn(), *(kept.keys() - still)}

    async def _restore_notes(self, saved: _Snapshot) -> None:
        """Take up the programs that were cut off, with the talk before each of them."""
        try:
            self.notes.earlier = ProgramNotes.calls_of(saved.earlier_changes)
            self.notes.unchecked = bool(self.notes.earlier)
            for step, stored in saved.programs.items():
                talk = _messages(
                    await _restore_media(stored["messages"], self.media_resolver)
                )
                if not talk or not isinstance(talk[-1], ModelResponse):
                    raise ValueError("no program to go on from")
                self.notes.steps[step] = StepNotes(
                    talk,
                    ProgramNotes.calls_of(stored["calls"]),
                    printed=dict(stored["printed"]),
                    ended=dict(stored["ended"]),
                )
        except (KeyError, TypeError, ValueError) as exc:
            raise CheckpointUnavailable("checkpoint program notes are invalid") from exc

    async def save_inside(self) -> None:
        """Save around a change of a program, while its step is at work."""
        self.count_use()
        await self.save("step_inflight")

    def _active_agents(self, saved: _Snapshot) -> frozenset[str] | None:
        """The steps at work in ``saved``, or ``None`` when an effect is uncertain.

        The host knows the child of an agent step by its run and task, so to ask again
        starts nothing twice. A step whose program was cut off goes on from the notes of
        its calls. Beside a call that waits for a person, a step of the model without a
        note begins anew: each change is saved before it is sent, so it sent none. No
        other step has such a promise.
        """
        active = frozenset(
            key
            for key, state in saved.task_states.items()
            if state is TaskStatus.ACTIVE
        )
        if not active:
            return None if saved.phase == "step_inflight" else active
        graph = self.plan.dependency_plan
        agents = {
            task.task_id
            for task in (graph.tasks if graph is not None else ())
            if task.agent is not None
        }
        works = {
            task.task_id
            for task in (graph.tasks if graph is not None else ())
            if task.call is None and task.approval is None and task.decision is None
        }
        safe = agents | saved.programs.keys() | (works if saved.parked else set())
        return active if active <= safe else None

    def _validate_shape(self, saved: _Snapshot) -> None:
        graph = self.plan.dependency_plan
        if graph is None:
            max_steps = min(len(self.plan.steps), max(self.plan.stop.max_steps, 0))
            # A serial checkpoint carries only completed step markers.
            step_markers = {f"step:{index}" for index in range(saved.next_step)}
            if set(saved.programs) - {f"step:{saved.next_step}"}:
                raise CheckpointUnavailable("checkpoint program step is invalid")
            done = {
                k: v for k, v in saved.task_states.items() if k not in saved.programs
            }
            if set(done) - step_markers or any(
                state is not TaskStatus.DONE for state in done.values()
            ):
                raise CheckpointUnavailable("checkpoint step state is invalid")
            if saved.dependency_outputs or saved.task_messages:
                raise CheckpointUnavailable("checkpoint dependency state is invalid")
            if saved.next_step > max_steps or len(saved.outputs) != saved.next_step:
                raise CheckpointUnavailable("checkpoint step position is invalid")
            if saved.run_status is RunStatus.COMPLETED and saved.next_step != max_steps:
                raise CheckpointUnavailable("checkpoint completion position is invalid")
            if saved.run_status.stop_reason is not None and not (
                saved.outputs
                and any(
                    marker in saved.outputs[-1]
                    for marker in self.plan.stop.stop_markers
                )
            ):
                raise CheckpointUnavailable("checkpoint stop state is invalid")
            if saved.next_step and not saved.messages:
                raise CheckpointUnavailable("checkpoint message history is missing")
            return
        nodes = {task.task_id: task for task in graph.tasks}
        if (set(saved.task_states) | set(saved.programs)) - nodes.keys():
            raise CheckpointUnavailable("checkpoint dependency task set is invalid")
        completed = {
            key for key, state in saved.task_states.items() if state is TaskStatus.DONE
        }
        if set(saved.dependency_outputs) != completed:
            raise CheckpointUnavailable("checkpoint dependency outputs are incomplete")
        if set(saved.task_messages) - completed:
            raise CheckpointUnavailable("checkpoint dependency history is invalid")
        ended = {key for key, state in saved.task_states.items() if state.is_terminal}
        if set(saved.step_ends) - ended or (ended - completed) - set(saved.step_ends):
            raise CheckpointUnavailable("checkpoint step ends are invalid")
        for key in completed:
            # Such a step may have gone on without a result of each dependency.
            free = nodes[key].starts_after == "end" or nodes[key].join is not None
            if not free and not set(nodes[key].depends_on) <= completed:
                raise CheckpointUnavailable("checkpoint dependency order is invalid")
        if saved.next_step < len(completed) or saved.next_step > len(nodes):
            raise CheckpointUnavailable(
                "checkpoint dependency step position is invalid"
            )
        if (
            saved.run_status is RunStatus.COMPLETED
            and graph.output_task_id not in completed
        ):
            raise CheckpointUnavailable("checkpoint dependency completion is invalid")
        if (
            saved.run_status.stop_reason is not None
            and graph.output_task_id not in completed
        ):
            raise CheckpointUnavailable("checkpoint dependency stop state is invalid")

    def usage(self) -> RunUsage:
        return RunUsage(
            requests=self.state.usage.get("requests", 0),
            tool_calls=self.state.usage.get("tool_calls", 0),
            input_tokens=self.state.usage.get("input_tokens", 0),
            output_tokens=self.state.usage.get("output_tokens", 0),
        )

    def _worked(self) -> float:
        """The seconds since the start or the restore in which the run did not only wait."""
        held = self.clock.held_s if self.clock is not None else 0.0
        return max(0.0, time.monotonic() - self.started - held)

    def remaining_timeout(self) -> float:
        return max(
            0.0,
            self.plan.budget.timeout_seconds - self.elapsed - self._worked(),
        )

    def mark_inflight(self, task_id: str) -> None:
        if not isinstance(task_id, str) or not task_id:
            raise CheckpointUnavailable("checkpoint task identity is invalid")
        from .dependency import transition_task  # local: import cycle

        current = self.task_states.get(task_id, TaskStatus.BLOCKED)
        if current is TaskStatus.BLOCKED:
            # The scheduler only marks a task inflight once every parent is
            # done and a model-call permit is held for it.
            current = transition_task(current, "deps_met", {"all_parents_done": True})
        self.task_states[task_id] = transition_task(
            current, "dispatch", {"permit_held": True}
        )

    def complete_step(self, step_marker: str) -> None:
        """Accept the completion of one serial step's effect marker."""
        from .dependency import transition_task  # local: import cycle

        current = self.task_states.get(step_marker, TaskStatus.ACTIVE)
        self.task_states[step_marker] = transition_task(
            current, "complete", {"run_running": True}
        )

    def record_completed(
        self,
        task_id: str,
        output: Any,
        history: list[Any] | None = None,
    ) -> None:
        from .dependency import transition_task  # local: import cycle

        # The scheduler only records a completion the task machine already
        # admitted; the snapshot mirrors that admitted state.
        current = self.task_states.get(task_id, TaskStatus.ACTIVE)
        self.task_states[task_id] = transition_task(
            current, "complete", {"run_running": True}
        )
        self.dependency_outputs[task_id] = json.loads(_canonical(output))
        if history is not None:
            self.task_histories[task_id] = list(history)

    def record_end(
        self, task_id: str, status: TaskStatus, end: Mapping[str, Any]
    ) -> None:
        """Keep how a step ended that has no output, as the scheduler admitted it."""
        self.task_states[task_id] = status
        self.step_ends[task_id] = json.loads(_canonical(dict(end)))

    async def save(
        self,
        phase: Literal["completed", "step_inflight"],
        *,
        task_id: str | None = None,
        output: Any = None,
        history: list[Any] | None = None,
    ) -> None:
        """Publish one canonical before-effect or completed-step snapshot."""
        # Programs of steps side by side save too; the later content is the later save.
        async with self._saving:
            await self._save(phase, task_id, output, history)

    async def _save(
        self,
        phase: Literal["completed", "step_inflight"],
        task_id: str | None,
        output: Any,
        history: list[Any] | None,
    ) -> None:
        if task_id is not None and phase == "step_inflight":
            self.mark_inflight(task_id)
        elif task_id is not None and phase == "completed":
            self.record_completed(task_id, output, history)
        # The snapshot records the run state exactly as it is; no terminal
        # state is inferred for a run that has not reached it yet.
        if self.state.status not in (
            RunStatus.RUNNING,
            RunStatus.COMPLETED,
            RunStatus.STOPPED_REQUESTED,
            RunStatus.STOPPED_BUDGET,
            RunStatus.STOPPED_CANCELLED,
        ):
            raise CheckpointUnavailable("checkpoint run state is invalid")
        if self.inflight_tasks and phase != "step_inflight":
            # A completed task can be published while another parallel task is
            # active.  Preserve the uncertainty marker in that snapshot.
            phase = "step_inflight"
        usage = _usage_values(
            {
                key: self.state.usage.get(key, 0)
                for key in (
                    "requests",
                    "tool_calls",
                    "input_tokens",
                    "output_tokens",
                    "total_tokens",
                )
            }
        )
        serial_next = len(self.state.outputs)
        next_step = (
            serial_next if self.plan.dependency_plan is None else self.state.step
        )
        spent = self.spent if self.clock is None else self.clock.spent()
        noted = self.notes.fields(
            lambda talk: _strip_media(
                ModelMessagesTypeAdapter.dump_python(list(talk), mode="json")
            )
        )
        snapshot = _Snapshot(
            run_id=self.state.run_id,
            admission_identity=self.admission_identity,
            plan_digest=self.digest,
            phase=phase,
            task_states=dict(self.task_states),
            next_step=next_step,
            messages=_strip_media(
                ModelMessagesTypeAdapter.dump_python(self.history, mode="json")
            ),
            task_messages={
                key: _strip_media(
                    ModelMessagesTypeAdapter.dump_python(value, mode="json")
                )
                for key, value in self.task_histories.items()
            },
            dependency_outputs=self.dependency_outputs,
            usage=usage,
            program_reads=self.state.inside.reads,
            program_changes=self.state.inside.changes,
            outputs=list(self.state.outputs),
            run_status=self.state.status,
            elapsed_seconds=self.elapsed + self._worked(),
            open_seconds=spent.open_s,
            place_seconds=spent.place_s,
            step_ends=self.step_ends,
            alternatives=[one.fields() for one in self.state.ways.declared.values()],
            went_without=self.state.ways.went_without,
            programs={
                step: one
                for step, one in noted["steps"].items()
                if self.task_states.get(step) is TaskStatus.ACTIVE
            },
            earlier_changes=noted["earlier"],
            parked=self.notes.parked,
        )
        content = _canonical(snapshot.model_dump(mode="json"))
        if len(content.encode("utf-8")) > MAX_CHECKPOINT_BYTES:
            raise CheckpointUnavailable("checkpoint exceeds native content limit")
        await self.port.save(content)
