"""An answer that the model cut off is never a result (MERISTEM-RUN-R030)."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic_ai.messages import ModelResponse, TextPart
from pydantic_ai.models.function import FunctionModel

from meristem.graph.executor import run
from meristem.graph.own_settings import own_plan
from meristem.graph.state import (
    DependencyPlan,
    RunPlan,
    RunRequest,
    RunStatus,
    RunTask,
)
from meristem.host_ports import HostPorts
from meristem.rlm.runner import config_of, run_rlm

pytestmark = [pytest.mark.asyncio, pytest.mark.spec("MERISTEM-RUN-R030")]
CUT_OFF = "budget: the answer of the model was cut off at its length limit"


class _Model:
    """Answers each request; the ones in ``cut`` end at the length limit."""

    def __init__(self, *cut: int, end: Any = "length") -> None:
        self.cut, self.end, self.asked = cut, end, 0
        self.model = FunctionModel(self.answer)

    async def answer(self, _messages: Any, _info: Any) -> ModelResponse:
        self.asked += 1
        reason = self.end if self.asked in self.cut else "stop"
        return ModelResponse(
            parts=[TextPart(f"answer {self.asked}")], finish_reason=reason
        )


def _chain(model: _Model) -> RunPlan:
    tasks = (RunTask("a", "first"), RunTask("b", "second", ("a",)))
    graph = DependencyPlan(tasks, "b", 1, "plan:cut")
    return own_plan(model=model.model, dependency_plan=graph)


async def test_a_cut_off_answer_ends_the_run_as_stopped() -> None:
    model = _Model(1)
    result = await run(
        RunRequest(task="t"), plan=own_plan(model=model.model, steps=("t",))
    )
    assert result.status is RunStatus.STOPPED_BUDGET
    assert str(result.error).startswith(CUT_OFF)
    assert result.output == ""


async def test_no_step_reads_a_cut_off_answer() -> None:
    model = _Model(1)
    result = await run(RunRequest(task="t"), plan=_chain(model))
    assert result.status is RunStatus.STOPPED_BUDGET
    assert str(result.error).startswith(CUT_OFF)
    assert (result.output, model.asked) == ("", 1)


@pytest.mark.parametrize(
    ("end", "said"), [("content_filter", "its content filter"), ("error", "an error")]
)
async def test_an_answer_that_a_filter_or_an_error_ended_fails_the_run(
    end: str, said: str
) -> None:
    for plan_of in (_chain, lambda m: own_plan(model=m.model, steps=("t", "u"))):
        model = _Model(1, end=end)
        result = await run(RunRequest(task="t"), plan=plan_of(model))
        assert (result.status, result.output) == (RunStatus.FAILED, "")
        assert f"the answer of the model was ended by {said}" in str(result.error)
        assert model.asked == 1


async def test_a_model_that_names_no_end_is_believed() -> None:
    result = await run(RunRequest(task="t"), plan=_chain(_Model(1, end=None)))
    assert (result.status, result.output) == (RunStatus.COMPLETED, "answer 2")


async def test_a_whole_answer_is_a_result_as_before() -> None:
    result = await run(RunRequest(task="t"), plan=_chain(_Model()))
    assert (result.status, result.output) == (RunStatus.COMPLETED, "answer 2")


async def test_a_recursive_run_fails_with_a_cut_off_answer() -> None:
    config = config_of(own_plan(model=_Model(1).model))
    answer = await run_rlm("t", input_text="x", config=config, ports=HostPorts())
    assert not answer["ok"] and "cut off" in answer["error"], answer
