"""The same refused call again and again is noticed (MERISTEM-RUN-R031).

A model can send a call that was refused once more, and then again. The run then uses up
its requests and does no work. So each refusal of a tool has a state: after the third equal
one the model gets a hint, and after :data:`END_AT` the run ends with its own reason.
"""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass, replace
from enum import StrEnum
from types import MappingProxyType
from typing import Any

from pydantic_ai import RunContext
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.exceptions import UsageLimitExceeded
from pydantic_ai.messages import (
    ModelRequest,
    RetryPromptPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models import ModelRequestContext
from pydantic_ai.tools import ToolDefinition

from meristem.harness.program_calls import OpenPrograms

__all__ = [
    "END_AT",
    "HINT_AT",
    "RefusalEvent",
    "RefusalState",
    "RefusalTransitionRefused",
    "RefusedAgain",
    "RefusedCalls",
    "refusal_of",
    "transition_refusal",
]

HINT_AT = 3
END_AT = 6


class RefusalState(StrEnum):
    """How one refusal of one tool stands since the last success of that tool."""

    CLEAR = "clear"
    REFUSED = "refused"
    HINTED = "hinted"
    GIVEN_UP = "given_up"


class RefusalEvent(StrEnum):
    """What can happen to a refusal."""

    SAME_REFUSAL = "same_refusal"
    HINT_DUE = "hint_due"
    END_DUE = "end_due"
    SUCCEEDED = "succeeded"


#: Legal edges ``(from, event) -> to``. A run that gave up has no way on.
_EDGES: Mapping[tuple[RefusalState, RefusalEvent], RefusalState] = MappingProxyType(
    {
        (RefusalState.CLEAR, RefusalEvent.SAME_REFUSAL): RefusalState.REFUSED,
        (RefusalState.REFUSED, RefusalEvent.SAME_REFUSAL): RefusalState.REFUSED,
        (RefusalState.REFUSED, RefusalEvent.HINT_DUE): RefusalState.HINTED,
        (RefusalState.REFUSED, RefusalEvent.SUCCEEDED): RefusalState.CLEAR,
        (RefusalState.HINTED, RefusalEvent.SAME_REFUSAL): RefusalState.HINTED,
        (RefusalState.HINTED, RefusalEvent.END_DUE): RefusalState.GIVEN_UP,
        (RefusalState.HINTED, RefusalEvent.SUCCEEDED): RefusalState.CLEAR,
    }
)


class RefusalTransitionRefused(RuntimeError):
    """An event that the machine of a refusal does not admit."""

    machine = "refused_call"
    code = "REFUSED_CALL_TRANSITION_REFUSED"

    def __init__(self, state: RefusalState, event: RefusalEvent) -> None:
        super().__init__(f"refused call transition refused: {state} + {event}")
        self.state, self.event = state, event


def transition_refusal(state: RefusalState, event: RefusalEvent) -> RefusalState:
    """The state after ``event``, or a typed refusal."""
    after = _EDGES.get((state, event))
    if after is None:
        raise RefusalTransitionRefused(state, event)
    return after


class RefusedAgain(UsageLimitExceeded):
    """The model sent the same refused call too often, so the run ends."""

    def __init__(self, tool: str) -> None:
        super().__init__(f"the same call of {tool} was refused again and again")
        self.tool = tool


@dataclass(slots=True)
class _Standing:
    """One refusal of one tool, and how often it came since the tool last succeeded."""

    state: RefusalState = RefusalState.CLEAR
    times: int = 0

    def again(self) -> None:
        self.times += 1
        self.state = transition_refusal(self.state, RefusalEvent.SAME_REFUSAL)
        if self.times == HINT_AT:
            self.state = transition_refusal(self.state, RefusalEvent.HINT_DUE)
        elif self.times == END_AT:
            self.state = transition_refusal(self.state, RefusalEvent.END_DUE)


def _read(content: Any) -> Any:
    """The content of a tool's answer; some hosts hand on its JSON text."""
    if not isinstance(content, str) or not content.startswith("{"):
        return content
    try:
        return json.loads(content)
    except ValueError:
        return content


def _refused_answer(content: Any) -> Any:
    """What an answer says about its refusal, or ``None`` for one that is none."""
    if isinstance(content, str):
        return content if content.startswith("refused: ") else None
    if not isinstance(content, Mapping):
        return None
    if "refused" in content:
        return content["refused"]
    if content.get("status") == "invalid_plan":
        return content.get("wrong")
    if content.get("ok") is not False:
        return None
    error = content.get("error")
    if not isinstance(error, Mapping):
        return "refused"
    # Each call has an id of its own, and that makes no two refusals different.
    return {key: value for key, value in error.items() if key != "request_id"}


def refusal_of(part: ToolReturnPart | RetryPromptPart) -> str | None:
    """The refusal in ``part`` in a form that can be compared; ``None`` for a success."""
    if isinstance(part, RetryPromptPart):
        told: Any = part.content
        if not isinstance(told, str):
            told = [[list(error["loc"]), error["type"]] for error in told]
    elif part.outcome == "success":
        told = _refused_answer(_read(part.content))
    else:
        told = part.content or part.outcome
    if told is None:
        return None
    return json.dumps(told, sort_keys=True, default=str)


class RefusedCalls(AbstractCapability[Any]):
    """Watches the answers of the tools of one agent run."""

    def __init__(self, programs: OpenPrograms | None = None) -> None:
        self._programs = OpenPrograms() if programs is None else programs
        self._seen: set[str] = set()
        self._tools: dict[str, dict[str, _Standing]] = defaultdict(dict)

    async def for_run(self, ctx: RunContext[Any]) -> RefusedCalls:
        """Each agent run counts for itself."""
        return RefusedCalls(self._programs)

    async def after_tool_execute(
        self,
        ctx: RunContext[Any],
        *,
        call: ToolCallPart,
        tool_def: ToolDefinition,
        args: dict[str, Any],
        result: Any,
    ) -> Any:
        """Look at an answer inside of a program, which the talk does not show.

        An equal refusal counts once for each program: a loop over many items may well
        get the same one for each of them.
        """
        program = self._programs.around(ctx, call)
        if program is not None:
            said = ToolReturnPart(call.tool_name, result, call.tool_call_id)
            refusal = refusal_of(said)
            counted = f"{program.call_id} {call.tool_name} {refusal}"
            if refusal is None or counted not in self._seen:
                self._seen.add(counted)
                self._take(said)
        return result

    async def before_model_request(
        self, ctx: RunContext[Any], request_context: ModelRequestContext
    ) -> ModelRequestContext:
        """Look at the new answers; hint at an equal refusal, or end the run."""
        for message in ctx.messages:
            if isinstance(message, ModelRequest):
                for part in message.parts:
                    if isinstance(part, ToolReturnPart | RetryPromptPart):
                        self._take(part)
        hint = self._hint()
        if hint is None:
            return request_context
        messages = [
            *request_context.messages,
            ModelRequest(parts=[UserPromptPart(hint)]),
        ]
        return replace(request_context, messages=messages)

    def _take(self, part: ToolReturnPart | RetryPromptPart) -> None:
        tool = part.tool_name
        if tool is None or part.tool_call_id in self._seen:
            return
        self._seen.add(part.tool_call_id)
        refusal = refusal_of(part)
        if refusal is None:
            self._succeeded(tool)
            return
        # A program that hands on the refusal of its call is that one refusal.
        # The text of a fault holds the program around it, so the call is compared.
        if (fault := self._programs.faults.get(part.tool_call_id)) is not None:
            tool, refusal = fault
        else:
            tool = self._programs.named(tool, part.tool_call_id)
        if f"{part.tool_call_id} {tool} {refusal}" in self._seen:
            return
        standing = self._tools[tool].setdefault(refusal, _Standing())
        standing.again()
        if standing.state is RefusalState.GIVEN_UP:
            raise RefusedAgain(tool)

    def _succeeded(self, tool: str) -> None:
        """The tool works again, so its earlier refusals count no more."""
        for refusal, standing in list(self._tools[tool].items()):
            standing.state = transition_refusal(standing.state, RefusalEvent.SUCCEEDED)
            if standing.state is RefusalState.CLEAR:
                del self._tools[tool][refusal]

    def _hint(self) -> str | None:
        """What the model is told while an equal refusal stands."""
        stuck = [
            tool
            for tool, refusals in self._tools.items()
            if any(each.state is RefusalState.HINTED for each in refusals.values())
        ]
        if not stuck:
            return None
        return (
            f"The run sees that {', '.join(stuck)} refused the same call at least "
            f"{HINT_AT} times for the same reason. Do not send it again as it is. Correct "
            "what the last refusal names, go on without this call, or tell the person "
            f"what is missing. After {END_AT} equal refusals the run ends."
        )
