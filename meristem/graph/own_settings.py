"""The own configuration: the settings of a run that no host decides (MERISTEM-RUN-R038).

The records of a plan have no value of their own, so a host that leaves a limit out is
refused by its name. A caller that wants the values of this package asks for them here, by
a name that says where they come from.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Any, Final

from meristem.harness.program_bounds import ProgramBounds

from .run_clock import DEFAULT_MAX_HELD_SECONDS
from .state import (
    HarnessConfig,
    RecursionBounds,
    RunBudget,
    RunPlan,
    RunPlanUnavailable,
    RunRequest,
    StopRule,
)

#: Below so many candidates the harness cycle abstains.
DEFAULT_MIN_CANDIDATE_SLOTS = 2

_BUDGET: Final[Mapping[str, Any]] = MappingProxyType(
    {
        "request_limit": 50,
        "tool_calls_limit": 50,
        "total_tokens_limit": None,
        "timeout_seconds": 600.0,
        "max_held_seconds": DEFAULT_MAX_HELD_SECONDS,
        "max_open_seconds": None,
        "candidate_slots": None,
        "candidate_slots_min": None,
        "max_attachment_bytes": 1_048_576,
        "max_attachments": 8,
        "max_concurrent_requests": 4,
        "image_token_cost": 1000,
        "history_token_limit": None,
    }
)
_STOP: Final[Mapping[str, Any]] = MappingProxyType({"max_steps": 30})
_PROGRAM: Final[Mapping[str, Any]] = MappingProxyType(
    {
        "seconds": 30.0,
        "memory_bytes": 128 * 1024 * 1024,
        "calls": 1_000,
        "changes": 20,
        "run_reads": 1_000,
        "run_changes": 1_000,
        "printed_chars": 4_000,
        "faults": 10,
        "layers": (),
    }
)
_RECURSION: Final[Mapping[str, Any]] = MappingProxyType(
    {"max_depth": 3, "preview_chars": 500, "max_slice_chars": 20_000}
)
_HARNESS: Final[Mapping[str, Any]] = MappingProxyType(
    {
        "retries": 1,
        "tool_answer_chars": 24_000,
        "tool_history_chars": 400_000,
        "repeated_call_hint": 3,
        "repeated_call_end": 10,
    }
)


def own_budget(**limits: Any) -> RunBudget:
    """The budget of the own configuration, with ``limits`` in the place of its values."""
    return RunBudget(**{**_BUDGET, **limits})


def own_stop(**rule: Any) -> StopRule:
    """The stop rule of the own configuration."""
    return StopRule(**{**_STOP, **rule})


def own_program(**bounds: Any) -> ProgramBounds:
    """The bounds of a program from the own configuration."""
    return ProgramBounds(**{**_PROGRAM, **bounds})


def own_recursion(**bounds: Any) -> RecursionBounds:
    """The bounds of a recursive run from the own configuration."""
    return RecursionBounds(**{**_RECURSION, **bounds})


def own_harness(**settings: Any) -> HarnessConfig:
    """The harness settings of the own configuration."""
    made: dict[str, Any] = {**_HARNESS, **settings}
    made.setdefault("program", own_program())
    made.setdefault("recursion", own_recursion())
    return HarnessConfig(**made)


def own_plan(**parts: Any) -> RunPlan:
    """A plan whose budget, stop rule and harness are those of the own configuration."""
    parts.setdefault("budget", own_budget())
    parts.setdefault("stop", own_stop())
    parts.setdefault("harness", own_harness())
    return RunPlan(**parts)


def default_run_plan(request: RunRequest, config: Mapping[str, Any]) -> RunPlan:
    """The plan of the own configuration, for a run that no host decides.

    * model: ``request.model_id``, else ``config["agent_model"]``; none fails closed;
    * instructions: the named specialist's prompt, else ``config["system_prompt"]``;
    * steps: the task alone, prefixed by ``request.context`` when given;
    * tools: only ``request.allowed_tools`` (bound through the host) plus the
      toolsets the graph was built with; nothing is discovered;
    * budget, stop rule and harness: the values above, narrowed by
      ``request.max_steps`` and ``request.budget_tokens``.
    """
    model = request.model_id or config.get("agent_model")
    if not model:
        raise RunPlanUnavailable(
            "no model: register a run decision provider or name agent_model"
        )
    specialists = config.get("specialists") or {}
    instructions = str(
        specialists.get(request.agent_name) or config.get("system_prompt") or ""
    )
    prompt = request.task
    if request.context:
        prompt = f"{request.context}\n\n{request.task}"
    return own_plan(
        model=model,
        instructions=instructions,
        steps=(prompt,),
        tool_names=tuple(request.allowed_tools or ()),
        toolsets=tuple(config.get("toolsets") or ()),
        budget=own_budget(total_tokens_limit=request.budget_tokens),
        stop=own_stop(
            **({"max_steps": request.max_steps} if request.max_steps else {})
        ),
        harness=own_harness(response_format=request.response_format),
    )


__all__ = [
    "DEFAULT_MIN_CANDIDATE_SLOTS",
    "default_run_plan",
    "own_budget",
    "own_harness",
    "own_plan",
    "own_program",
    "own_recursion",
    "own_stop",
]
