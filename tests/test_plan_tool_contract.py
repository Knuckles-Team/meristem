"""The model can use ``update_plan`` from its contract, and reads why a call was refused."""

from __future__ import annotations

import json
from copy import deepcopy
from typing import Any

import program_support
import pytest
from pydantic_ai.messages import (
    ModelMessage,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
)
from pydantic_ai.models.function import FunctionModel
from pydantic_ai.toolsets import FunctionToolset

from meristem.graph.executor import run
from meristem.graph.own_settings import own_plan
from meristem.graph.state import RunRequest, RunStatus

pytestmark = pytest.mark.asyncio
GOOD = [{"text": "look", "status": "pending"}]
WRONG = [{"text": "look", "status": "later"}]
#: The model calls another tool in this turn.
LOOKS = object()


def look() -> str:
    """Another tool."""
    return "seen"


class _Model:
    """Calls ``update_plan`` with each value of ``sent``, and keeps every request."""

    def __init__(self, *sent: Any) -> None:
        self.sent, self.requests = list(sent), list[list[ModelMessage]]()
        self.tools: dict[str, Any] = {}

    def answer(self, messages: list[ModelMessage], info: Any) -> ModelResponse:
        self.requests.append(deepcopy(messages))
        self.tools = {t.name: t.parameters_json_schema for t in info.function_tools}
        if len(self.requests) > len(self.sent):
            return ModelResponse(parts=[TextPart("done")])
        items = self.sent[len(self.requests) - 1]
        if items is LOOKS:
            return ModelResponse(parts=[program_support.call("look")])
        return ModelResponse(parts=[ToolCallPart("update_plan", {"items": items})])

    async def work(self) -> None:
        tools = (FunctionToolset([look]),)
        plan = own_plan(
            model=FunctionModel(self.answer), steps=("task",), toolsets=tools
        )
        result = await run(RunRequest(task="task"), plan=plan)
        assert result.status is RunStatus.COMPLETED

    def calls(self, request: int) -> list[Any]:
        """The arguments of each plan call that this request shows."""
        parts = [part for message in self.requests[request] for part in message.parts]
        return [part.args for part in parts if isinstance(part, ToolCallPart)]

    def answers(self, request: int) -> list[Any]:
        parts = [part for message in self.requests[request] for part in message.parts]
        return [part.content for part in parts if isinstance(part, ToolReturnPart)]


@pytest.mark.spec("MERISTEM-RUN-R001.4.2")
async def test_the_contract_describes_each_item() -> None:
    model = _Model()
    await model.work()
    items = model.tools["update_plan"]["properties"]["items"]
    assert items["type"] == "array"
    assert items["items"]["required"] == ["text", "status"]
    fields = items["items"]["properties"]
    assert fields["text"]["type"] == "string"
    assert fields["status"]["enum"] == ["pending", "in_progress", "done"]


@pytest.mark.spec("MERISTEM-RUN-R001.4.2")
async def test_a_refusal_names_the_field_and_an_example() -> None:
    model = _Model([*GOOD, *WRONG])
    await model.work()
    [refused] = model.answers(1)
    assert refused["status"] == "invalid_plan"
    assert [wrong["field"] for wrong in refused["wrong"]] == ["items.1.status"]
    assert "later" not in json.dumps(refused)  # the reason repeats nothing of the plan
    again = _Model(refused["example"]["items"])
    await again.work()
    assert again.answers(1)[0]["status"] == "updated"


@pytest.mark.spec("MERISTEM-RUN-R001.4.3")
async def test_the_last_refusal_stays_until_the_tool_succeeds() -> None:
    other = [{"text": "read", "status": "maybe"}]
    model = _Model(WRONG, other, LOOKS, LOOKS, GOOD, LOOKS)
    await model.work()
    # Turns later the model still reads what it sent last, and why that was refused.
    looked = {"code": "await look()"}
    assert model.calls(4) == [{}, {"items": other}, looked, looked]
    assert "wrong" not in model.answers(4)[0]
    assert model.answers(4)[1]["wrong"][0]["field"] == "items.0.status"
    # After a success nothing of the refused calls is left.
    assert model.calls(6) == [{}, {}, looked, looked, {}, looked]
    assert "wrong" not in json.dumps(model.answers(6))


@pytest.mark.spec("MERISTEM-RUN-R001.4.2")
@pytest.mark.parametrize(
    ("sent", "status"),
    [
        (json.dumps(GOOD), "updated"),
        (json.dumps(WRONG), "invalid_plan"),
        (json.dumps({"items": GOOD}), "invalid_plan"),
        (f"{json.dumps(GOOD)} and more", "invalid_plan"),
        ("look", "invalid_plan"),
        ([json.dumps(GOOD[0])], "invalid_plan"),
    ],
)
async def test_only_the_text_of_a_whole_list_is_read(sent: Any, status: str) -> None:
    model = _Model(sent)
    await model.work()
    assert model.answers(1)[0]["status"] == status
