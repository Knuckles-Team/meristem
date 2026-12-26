"""The same call with the same answer again and again is noticed (MERISTEM-RUN-R035)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import program_support
import pytest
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
from meristem.graph.own_settings import own_harness, own_plan
from meristem.graph.state import (
    HarnessConfig,
    RunRequest,
    RunResult,
    RunStatus,
)

pytestmark = pytest.mark.spec("MERISTEM-RUN-R035")
ENDED = "budget: the same call of look gave the same answer again and again"
BOUNDS = own_harness(repeated_call_hint=3, repeated_call_end=5)


class _Run:
    """The model calls ``look``; ``ask`` gives its argument and ``answer`` its result."""

    def __init__(
        self,
        answer: Callable[[int], Any],
        calls: int,
        ask: Callable[[int], str] = lambda _number: "same",
    ) -> None:
        self._answer, self._calls, self._ask, self.sent = answer, calls, ask, 0
        self.hinted: list[int] = []

    def look(self, at: str) -> Any:
        """Look at something."""
        self.sent += 1
        return self._answer(self.sent)

    def _model(self, messages: list[ModelMessage], _info: Any) -> ModelResponse:
        parts = [
            part
            for each in messages
            if isinstance(each, ModelRequest)
            for part in each.parts
            if isinstance(part, UserPromptPart)
        ]
        if any("gave the same answer" in str(part.content) for part in parts):
            self.hinted.append(self.sent)
        if self.sent >= self._calls:
            return ModelResponse(parts=[TextPart("done")])
        return ModelResponse(
            parts=[program_support.call("look", {"at": self._ask(self.sent)})]
        )

    async def work(self, harness: HarnessConfig = BOUNDS) -> RunResult:
        tools = FunctionToolset([Tool(self.look, max_retries=99)])
        plan = own_plan(
            model=FunctionModel(self._model),
            steps=("task",),
            toolsets=(tools,),
            harness=harness,
        )
        return await run(RunRequest(task="task"), plan=plan)


@pytest.mark.asyncio
@pytest.mark.parametrize("size", [1, 60_000])
async def test_equal_calls_with_equal_answers_bring_a_hint_and_then_the_end(
    size: int,
) -> None:
    stuck = _Run(lambda n: {"text": "x" * size, "request_id": f"r{n}"}, 40)
    result = await stuck.work()
    assert result.status is RunStatus.STOPPED_BUDGET
    assert str(result.error).startswith(ENDED)
    assert stuck.sent == 5
    assert stuck.hinted == [3, 4]


@pytest.mark.asyncio
async def test_another_answer_ends_the_count() -> None:
    waits = _Run(lambda n: {"state": "done" if n % 4 == 0 else "running"}, 20)
    result = await waits.work()
    assert (result.status, result.output) == (RunStatus.COMPLETED, "done")
    assert waits.hinted == [3, 7, 11, 15, 19]


@pytest.mark.asyncio
async def test_other_arguments_bring_no_hint() -> None:
    works = _Run(lambda _n: {"found": []}, 12, ask=str)
    assert (await works.work()).status is RunStatus.COMPLETED
    assert works.hinted == []


@pytest.mark.asyncio
async def test_a_failed_call_ends_the_count() -> None:
    works = _Run(
        lambda n: {"refused": f"code {n}"} if n % 3 == 0 else {"found": []}, 14
    )
    assert (await works.work()).status is RunStatus.COMPLETED
    assert works.hinted == []


@pytest.mark.asyncio
async def test_a_bound_of_zero_is_never_met() -> None:
    silent = own_harness(repeated_call_hint=0, repeated_call_end=0)
    works = _Run(lambda _n: {"found": []}, 20)
    assert (await works.work(silent)).status is RunStatus.COMPLETED
    assert works.hinted == []


@pytest.mark.asyncio
async def test_the_end_comes_without_a_hint_too() -> None:
    no_hint = own_harness(repeated_call_hint=0, repeated_call_end=4)
    stuck = _Run(lambda _n: {"found": []}, 20)
    assert str((await stuck.work(no_hint)).error).startswith(ENDED)
    assert (stuck.sent, stuck.hinted) == (4, [])
