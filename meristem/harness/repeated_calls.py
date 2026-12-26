"""The same call with the same answer again and again is noticed (MERISTEM-RUN-R035).

A model can repeat a call that succeeds and learn nothing from it. Its states and edges are
those of a refused call: a hint first, and then the end of the run with its own reason. The
host sets both bounds. Another answer ends the count, so a run can wait for a change.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import Any

from pydantic_ai import RunContext
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.exceptions import UsageLimitExceeded
from pydantic_ai.messages import (
    ModelRequest,
    ToolCallPart,
    ToolReturn,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models import ModelRequestContext
from pydantic_ai.tools import ToolDefinition

from meristem.harness.program_calls import OpenPrograms
from meristem.harness.refused_calls import (
    RefusalEvent,
    RefusalState,
    refusal_of,
    transition_refusal,
)

__all__ = ["RepeatedAgain", "RepeatedCalls"]


class RepeatedAgain(UsageLimitExceeded):
    """The model sent the same call too often and got the same answer each time."""

    def __init__(self, tool: str) -> None:
        super().__init__(
            f"the same call of {tool} gave the same answer again and again"
        )
        self.tool = tool


@dataclass(slots=True)
class _Standing:
    """The last answer to one call, and how often it came in a row."""

    answer: str
    #: What the person and the model are told that was called.
    tool: str
    times: int = 0
    state: RefusalState = field(default=RefusalState.CLEAR)


def _without_ids(value: Any) -> Any:
    """``value`` without the ids of calls: they make no two answers different."""
    if isinstance(value, Mapping):
        kept = {key: part for key, part in value.items() if key != "request_id"}
        return {key: _without_ids(part) for key, part in kept.items()}
    if isinstance(value, list | tuple):
        return [_without_ids(part) for part in value]
    return value


def _digest(value: Any) -> str:
    """``value`` in a form that can be compared; no content is kept."""
    if isinstance(value, ToolReturn):
        value = value.return_value
    text = json.dumps(_without_ids(value), sort_keys=True, default=str)
    return hashlib.sha256(text.encode()).hexdigest()


class RepeatedCalls(AbstractCapability[Any]):
    """Watches the calls of one agent run that succeed; a bound of zero is never met."""

    def __init__(
        self, hint_at: int, end_at: int, programs: OpenPrograms | None = None
    ) -> None:
        self._hint_at, self._end_at = hint_at, end_at
        self._programs = OpenPrograms() if programs is None else programs
        self._calls: dict[tuple[str, str], _Standing] = {}

    async def for_run(self, ctx: RunContext[Any]) -> RepeatedCalls:
        """Each agent run counts for itself."""
        return RepeatedCalls(self._hint_at, self._end_at, self._programs)

    async def after_tool_execute(
        self,
        ctx: RunContext[Any],
        *,
        call: ToolCallPart,
        tool_def: ToolDefinition,
        args: dict[str, Any],
        result: Any,
    ) -> Any:
        """Count an answer that equals the last one to the same call."""
        if self._programs.around(ctx, call) is not None:
            # A program may poll or loop; its own answer is what brings nothing new.
            return result
        key = (call.tool_name, _digest(args))
        said = ToolReturnPart(call.tool_name, result, call.tool_call_id)
        if refusal_of(said) is not None:
            self._calls.pop(key, None)
            return result
        answer = _digest(result)
        standing = self._calls.get(key)
        if standing is None or standing.answer != answer:
            standing = self._calls[key] = _Standing(
                answer, self._programs.named(call.tool_name, call.tool_call_id)
            )
        self._again(standing)
        return result

    def _again(self, standing: _Standing) -> None:
        if standing.state is RefusalState.GIVEN_UP:
            return
        standing.times += 1
        standing.state = transition_refusal(standing.state, RefusalEvent.SAME_REFUSAL)
        if standing.times == self._hint_at:
            standing.state = transition_refusal(standing.state, RefusalEvent.HINT_DUE)
        if standing.times == self._end_at:
            if standing.state is RefusalState.REFUSED:
                # The host wants no hint, but it wants the end.
                hinted = transition_refusal(standing.state, RefusalEvent.HINT_DUE)
                standing.state = hinted
            standing.state = transition_refusal(standing.state, RefusalEvent.END_DUE)

    def _in(self, state: RefusalState) -> list[str]:
        """The tools with a call in ``state``."""
        found = {each.tool for each in self._calls.values() if each.state is state}
        return sorted(found)

    async def before_model_request(
        self, ctx: RunContext[Any], request_context: ModelRequestContext
    ) -> ModelRequestContext:
        """Hint at a call that brings nothing new, or end the run."""
        if ended := self._in(RefusalState.GIVEN_UP):
            raise RepeatedAgain(ended[0])
        stuck = self._in(RefusalState.HINTED)
        if not stuck:
            return request_context
        hint = (
            f"The run sees that {', '.join(stuck)} gave the same answer to the same call "
            f"at least {self._hint_at} times. Sending it again brings nothing new. Use "
            "the answer that you have, change the call, or tell the person what is missing."
        )
        messages = [
            *request_context.messages,
            ModelRequest(parts=[UserPromptPart(hint)]),
        ]
        return replace(request_context, messages=messages)
