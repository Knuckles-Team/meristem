"""An answer that is too large for the model is kept and read in pages (MERISTEM-RUN-R033)."""

from __future__ import annotations

import json
from typing import Any

import program_support
import pytest
from pydantic_ai.messages import (
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolReturnPart,
)
from pydantic_ai.models.function import FunctionModel
from pydantic_ai.toolsets import FunctionToolset

from meristem.graph.executor import run
from meristem.graph.own_settings import own_harness, own_plan
from meristem.graph.state import RunRequest

pytestmark = pytest.mark.spec("MERISTEM-RUN-R033")
#: A list as a connector gives it: JSON as text, in the envelope of a call.
ARTISTS = [{"id": n, "name": f"artist {n}", "note": "x" * 80} for n in range(5_000)]
ENVELOPE = {"ok": True, "result": {"text": json.dumps({"Items": ARTISTS})}}
LIMIT = 6_000


class Model:
    """Makes the given calls one after the other, and keeps what each request held."""

    def __init__(self, *calls: tuple[str, dict[str, Any]]) -> None:
        self.calls, self.sizes = list(calls), list[int]()
        self.tools: list[set[str]] = []
        self.shown: list[dict[str, Any]] = []

    def __call__(self, messages: Any, info: Any) -> ModelResponse:
        parts = [
            part
            for message in messages
            if isinstance(message, ModelRequest)
            for part in message.parts
            if isinstance(part, ToolReturnPart)
        ]
        self.sizes.append(sum(len(part.model_response_str()) for part in parts))
        self.tools.append(set().union(*program_support.offered(info, messages)))
        self.shown = [part.content for part in parts]
        if len(self.tools) > len(self.calls):
            return ModelResponse(parts=[TextPart("done")])
        return ModelResponse(
            parts=[program_support.call(*self.calls[len(self.tools) - 1])]
        )


async def _run(model: Model, answers: Any = ENVELOPE, history: int = 400_000) -> int:
    """One run with a tool that gives ``answers``; how often that tool was called."""
    called: list[int] = []

    async def fetch(n: int = 0) -> Any:
        """Give the list."""
        called.append(n)
        return answers(n) if callable(answers) else answers

    plan = own_plan(
        model=FunctionModel(model),
        steps=("t",),
        toolsets=(FunctionToolset([fetch]),),
        harness=own_harness(tool_answer_chars=LIMIT, tool_history_chars=history),
    )
    result = await run(RunRequest(task="t"), plan=plan)
    assert result.status.value == "completed", result.error
    return len(called)


async def test_the_model_gets_a_first_page_and_is_told_that_there_is_more() -> None:
    model = Model(("fetch", {}))
    await _run(model)
    assert model.sizes[1] <= LIMIT * 1.2
    [first] = model.shown
    assert (first["whole"], first["characters"] > 500_000) == (False, True)
    page = first["first_page"]
    assert (page["path"], page["of"]) == ("result.text.Items", 5_000)
    assert page["items"][0]["item"]["name"] == "artist 0"
    assert page["next_start"] == len(page["items"])
    assert "result.text.Items: list of 5000" in "\n".join(first["shape"])
    assert "read_answer" in first["next"]
    # The tool to read on is offered only when there is something to read.
    assert ["read_answer" in tools for tools in model.tools] == [False, True]


async def test_every_item_can_be_reached_without_a_second_call() -> None:
    seen: list[int] = []
    calls: list[tuple[str, dict[str, Any]]] = [("fetch", {})]
    model = Model()
    model.calls = calls

    def on(messages: Any, info: Any) -> ModelResponse:
        answer = Model.__call__(model, messages, info)
        if model.shown:
            page = model.shown[-1].get("first_page", model.shown[-1])
            seen.extend(each["index"] for each in page["items"])
            if page["next_start"] is not None and len(calls) < 6:
                more = {"answer": "answer-1", "start": page["next_start"]}
                calls.append(("read_answer", more))
                return ModelResponse(parts=[program_support.call(*calls[-1])])
        return answer

    model_function: Any = on
    fetched = await _run(model_function)
    assert fetched == 1
    assert seen == list(range(len(seen))) and len(seen) > 100


@pytest.mark.parametrize(
    ("asked", "found"),
    [
        ({"find": "ARTIST 4321"}, [4321]),
        ({"find": "nobody"}, []),
        ({"path": "result.text.Items[7].name"}, "artist 7"),
    ],
)
async def test_the_model_finds_what_it_needs(asked: Any, found: Any) -> None:
    model = Model(("fetch", {}), ("read_answer", {"answer": "answer-1", **asked}))
    assert await _run(model) == 1
    page = model.shown[-1]
    if isinstance(found, str):
        assert page["text"] == found
    else:
        assert [each["index"] for each in page["items"]] == found
        assert page["next_start"] is None


async def test_a_long_text_is_read_by_words_and_by_place() -> None:
    text = "a word " * 9_000 + "the needle is here" + " and more" * 9_000
    model = Model(
        ("fetch", {}),
        ("read_answer", {"answer": "answer-1", "find": "needle"}),
        ("read_answer", {"answer": "answer-1", "start": len(text) - 10}),
    )
    await _run(model, text)
    first, words, end = model.shown
    assert first["first_page"]["text"] == text[: len(first["first_page"]["text"])]
    assert "the needle is here" in words["passages"][0]
    assert (end["text"], end["next_start"]) == (text[-10:], None)


@pytest.mark.parametrize(
    ("asked", "status"),
    [
        ({"answer": "answer-9"}, "no_such_answer"),
        ({"answer": "answer-1", "path": "result.other"}, "no_such_place"),
        ({"answer": "answer-1", "path": "result"}, "name_a_part"),
    ],
)
async def test_a_wrong_place_is_named_with_what_there_is(
    asked: dict[str, str], status: str
) -> None:
    model = Model(("fetch", {}), ("read_answer", asked))
    await _run(model)
    answer = model.shown[-1]
    assert answer["status"] == status
    assert answer.get("kept") == ["answer-1"] or answer["shape"]


async def test_one_item_that_is_larger_than_a_page_shows_its_shape() -> None:
    items = [{"id": 1, "body": "y" * 50_000}, {"id": 2, "body": "short"}]
    model = Model(("fetch", {}), ("read_answer", {"answer": "answer-1", "start": 1}))
    await _run(model, items)
    first, second = model.shown
    assert first["first_page"]["items"][0]["too_large"] == [
        "body: text of 50000 characters"
    ]
    assert first["first_page"]["next_start"] == 1
    assert second["items"][0]["item"]["id"] == 2


async def test_a_small_answer_is_given_as_it_is() -> None:
    model = Model(("fetch", {}))
    await _run(model, {"ok": True, "items": [1, 2]})
    assert model.shown == [{"ok": True, "items": [1, 2]}]
    assert not any("read_answer" in tools for tools in model.tools)


async def test_old_answers_are_set_aside_and_a_refusal_is_not() -> None:
    def answers(n: int) -> Any:
        if n == 0:
            return {"ok": False, "error": {"code": "NO", "message": "z" * 2_000}}
        return {"number": n, "text": "w" * 5_000}

    calls = [("fetch", {"n": n}) for n in range(10)]
    model = Model(*calls, ("read_answer", {"answer": "answer-1"}))
    await _run(model, answers, history=20_000)
    assert max(model.sizes) <= 20_000 + LIMIT
    refused, oldest, *_, again = model.shown
    assert refused["error"]["code"] == "NO"
    assert (oldest["kept_as"], oldest["whole"]) == ("answer-1", False)
    # Set aside is not lost.
    assert again["text"] == "w" * 5_000
