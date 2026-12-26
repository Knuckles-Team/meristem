"""Steps of a received plan that an agent of their own works on.

The host starts the agent and answers when it has ended. The harness only hands over the
step, checks the answer, and keeps what the steps after it have to know.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from pydantic_ai.usage import RunUsage

from meristem.core.alternatives import Alternative
from meristem.harness.program_calls import InsideCount
from meristem.host_ports import (
    AgentPin,
    AgentStep,
    AgentStepResult,
    AgentStepRunner,
    StepOutput,
)

from .state import RunTask

logger = logging.getLogger(__name__)

#: The reason of a step whose host answered with a fault and not with an end.
AGENT_STEP_FAILED = "AGENT_STEP_FAILED"
#: The reason of a step that only an arm not taken leads to.
ARM_NOT_TAKEN = "arm_not_taken"

_STATUSES = frozenset({"done", "failed", "refused", "cancelled"})
_USAGE = ("requests", "tool_calls", "input_tokens", "output_tokens")
_INSIDE = ("program_reads", "program_changes")


@dataclass(frozen=True, slots=True)
class AgentExecution:
    """An agent step that ended, whatever its end was."""

    result: AgentStepResult

    @property
    def output(self) -> str:
        return self.result.output


def is_pin(value: Any) -> bool:
    """Whether ``value`` names one agent in one definition."""
    return isinstance(value, AgentPin) and all(
        isinstance(part, str) and part.strip()
        for part in (value.agent_id, value.version, value.definition_digest)
    )


def pin_fields(pin: AgentPin) -> dict[str, str]:
    """The agent of a step, as events and checkpoints carry it."""
    return {
        "agent_id": pin.agent_id,
        "version": pin.version,
        "definition_digest": pin.definition_digest,
    }


def end_record(result: AgentStepResult) -> dict[str, Any]:
    """What is kept of an ended child beside its output."""
    return {
        "child_run_id": result.child_run_id,
        "output_ref": result.output_ref,
        "reason": result.reason,
        "usage": {name: result.usage.get(name, 0) for name in _USAGE},
    }


def child_usage(result: AgentStepResult) -> RunUsage:
    used = result.usage
    return RunUsage(
        requests=used.get("requests", 0),
        tool_calls=used.get("tool_calls", 0),
        input_tokens=used.get("input_tokens", 0),
        output_tokens=used.get("output_tokens", 0),
    )


def count_inside(result: AgentStepResult, inside: InsideCount) -> None:
    """Count what the programs of a step called, for the tree that it stands in."""
    used = result.usage
    inside.add(
        reads=used.get("program_reads", 0), changes=used.get("program_changes", 0)
    )


def _require_answer(value: Any) -> AgentStepResult:
    """Refuse an answer of the host that is none; nothing of it is guessed."""
    if not isinstance(value, AgentStepResult) or value.status not in _STATUSES:
        raise TypeError("the host answered an agent step with no end of it")
    texts = (value.output, value.output_ref, value.child_run_id, value.reason)
    if any(not isinstance(text, str) for text in texts):
        raise TypeError("an end of an agent step holds text only")
    if not isinstance(value.usage, Mapping) or any(
        type(value.usage.get(name, 0)) is not int or value.usage.get(name, 0) < 0
        for name in (*_USAGE, *_INSIDE)
    ):
        raise ValueError("the usage of an agent step is not a count")
    if value.status != "done" and not value.reason.strip():
        raise ValueError("an agent step without a result names its reason")
    return value


async def run_agent_step(port: AgentStepRunner, step: AgentStep) -> AgentExecution:
    """Hand one step to the host and wait until its agent has ended."""
    try:
        return AgentExecution(_require_answer(await port(step)))
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 - a fault of the host is an end of the step
        logger.warning("agent step failed in its host: %s", type(exc).__name__)
        return AgentExecution(
            AgentStepResult(status="failed", reason=AGENT_STEP_FAILED)
        )


def step_inputs(
    task: RunTask,
    outputs: Mapping[str, Any],
    ends: Mapping[str, Mapping[str, Any]],
) -> dict[str, StepOutput]:
    """The direct dependencies of an agent step, those without a result included."""
    inputs: dict[str, StepOutput] = {}
    for dep in task.depends_on:
        end = ends.get(dep, {})
        if dep in outputs:
            inputs[dep] = StepOutput(
                "done", outputs[dep], output_ref=end.get("output_ref", "")
            )
        elif task.starts_after == "end":
            inputs[dep] = StepOutput("missing", reason=missing_reason(end))
    return inputs


def step_way(task_id: str, dependency: str) -> Alternative:
    """The declared alternative that ``starts_after: end`` states for one dependency."""
    return Alternative(
        id=f"step.{task_id}.{dependency}",
        stands_for=dependency,
        label=f"the result of the step {dependency}",
        when=frozenset({"predecessor_ended"}),
        loss=frozenset({"complete"}),
        declared_by="plan",
    )


def prompt_inputs(
    task: RunTask,
    outputs: Mapping[str, Any],
    ends: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    """The same for a step that the harness itself executes, in the form of data."""
    inputs: dict[str, Any] = {}
    for dep, given in step_inputs(task, outputs, ends).items():
        if given.status == "missing":
            inputs[dep] = {"missing": True, "reason": given.reason}
        elif given.output_ref:
            # The output is not all of it; the step has to know that.
            inputs[dep] = {"output": given.value, "whole_output": given.output_ref}
        else:
            inputs[dep] = given.value
    return inputs


def missing_reason(end: Mapping[str, Any]) -> str:
    return end.get("reason") or ARM_NOT_TAKEN
