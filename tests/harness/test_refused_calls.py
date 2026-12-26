"""The same refused call again and again is noticed (MERISTEM-RUN-R031)."""

from __future__ import annotations

from collections.abc import Callable
from itertools import product
from typing import Any

import program_support
import pytest
from pydantic_ai import ModelRetry
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    TextPart,
    UserPromptPart,
)
from pydantic_ai.models.function import FunctionModel
from pydantic_ai.tools import Tool
from pydantic_ai.toolsets import FunctionToolset

from meristem.graph.executor import run
from meristem.graph.own_settings import own_plan
from meristem.graph.state import RunRequest, RunResult, RunStatus
from meristem.harness.refused_calls import (
    END_AT,
    HINT_AT,
    RefusalEvent,
    RefusalState,
    RefusalTransitionRefused,
    transition_refusal,
)

pytestmark = pytest.mark.spec("MERISTEM-RUN-R031")
ENDED = "budget: the same call of act was refused again and again"


def _refused(number: int, code: str = "INVALID_ARGUMENT") -> dict[str, Any]:
    error = {"code": code, "details": {"field": "x"}, "request_id": f"r{number}"}
    return {"ok": False, "error": error}


class _Run:
    """The model calls ``act`` again and again; ``answer`` is what the tool says."""

    def __init__(self, answer: Callable[[int], Any], calls: int) -> None:
        self._answer, self._calls, self.sent = answer, calls, 0
        self.requests: list[list[ModelMessage]] = []

    def act(self, op: str) -> Any:
        """Do something."""
        self.sent += 1
        return self._answer(self.sent)

    def _model(self, messages: list[ModelMessage], _info: Any) -> ModelResponse:
        self.requests.append(list(messages))
        if self.sent >= self._calls:
            return ModelResponse(parts=[TextPart("done")])
        return ModelResponse(
            parts=[program_support.call("act", {"op": f"o{self.sent}"})]
        )

    async def work(self) -> RunResult:
        tools = FunctionToolset([Tool(self.act, max_retries=99)])
        plan = own_plan(
            model=FunctionModel(self._model), steps=("task",), toolsets=(tools,)
        )
        return await run(RunRequest(task="task"), plan=plan)

    @property
    def hinted(self) -> list[int]:
        """After how many calls the model was given the hint."""
        return [
            number
            for number, messages in enumerate(self.requests)
            for message in messages
            if isinstance(message, ModelRequest)
            for part in message.parts
            if isinstance(part, UserPromptPart)
            and "refused the same call" in str(part.content)
        ]


@pytest.mark.asyncio
async def test_equal_refusals_bring_a_hint_and_then_the_end() -> None:
    stuck = _Run(_refused, 40)
    result = await stuck.work()
    assert result.status is RunStatus.STOPPED_BUDGET
    assert str(result.error).startswith(ENDED)
    assert stuck.sent == END_AT
    # The hint is there from the third refusal on, once in each request.
    assert stuck.hinted == list(range(HINT_AT, END_AT))


@pytest.mark.asyncio
async def test_a_retry_that_the_framework_asks_for_counts_too() -> None:
    def answer(_number: int) -> Any:
        raise ModelRetry("the field x is missing")

    stuck = _Run(answer, 40)
    assert str((await stuck.work()).error).startswith(ENDED)
    assert stuck.sent == END_AT


@pytest.mark.asyncio
async def test_two_refusals_in_turn_do_not_hide_each_other() -> None:
    stuck = _Run(lambda n: _refused(n, ("ONE", "OTHER")[n % 2]), 40)
    assert str((await stuck.work()).error).startswith(ENDED)
    assert stuck.sent == 2 * END_AT - 1


@pytest.mark.asyncio
async def test_a_success_ends_the_count() -> None:
    works = _Run(lambda n: {"ok": True} if n % END_AT == 0 else _refused(n), 30)
    result = await works.work()
    assert (result.status, result.output) == (RunStatus.COMPLETED, "done")


@pytest.mark.asyncio
async def test_different_refusals_and_results_bring_no_hint() -> None:
    for answer in (lambda n: _refused(n, f"CODE_{n}"), lambda _n: {"ok": True}):
        works = _Run(answer, 12)
        assert (await works.work()).status is RunStatus.COMPLETED
        assert works.hinted == []


_LEGAL = {
    ("clear", "same_refusal"): "refused",
    ("refused", "same_refusal"): "refused",
    ("refused", "hint_due"): "hinted",
    ("refused", "succeeded"): "clear",
    ("hinted", "same_refusal"): "hinted",
    ("hinted", "end_due"): "given_up",
    ("hinted", "succeeded"): "clear",
}


@pytest.mark.parametrize(("state", "event"), product(RefusalState, RefusalEvent))
def test_every_edge(state: RefusalState, event: RefusalEvent) -> None:
    after = _LEGAL.get((state.value, event.value))
    if after is not None:
        assert transition_refusal(state, event).value == after
        return
    with pytest.raises(RefusalTransitionRefused) as refused:
        transition_refusal(state, event)
    assert (refused.value.state, refused.value.event) == (state, event)
