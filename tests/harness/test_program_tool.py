"""Each tool of a run is a function in a program (MERISTEM-RUN-R037, .2, .4)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager, suppress
from typing import Any, Literal

import program_support
import pytest
from pydantic_ai import ModelRetry
from pydantic_ai.messages import (
    ModelMessage,
    ModelResponse,
    TextPart,
    ToolCallPart,
)
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel
from pydantic_ai.tools import Tool
from pydantic_ai.toolsets import FunctionToolset

from meristem.core import program_worker
from meristem.graph.budget import LiveSharedBudget
from meristem.graph.executor import run
from meristem.graph.own_settings import own_budget, own_harness, own_plan, own_program
from meristem.graph.state import (
    RunBudget,
    RunRequest,
    RunResult,
    RunStatus,
)
from meristem.harness.program_bounds import OUTSIDE_PROGRAM, ProgramBounds
from meristem.harness.program_calls import rows_of
from meristem.host_ports import HostPorts

READS = {"read_only": True}


class _Talk:
    """A model that sends these programs, one for each request, and what it reads."""

    def __init__(self, *programs: str) -> None:
        self._programs, self.answers = programs, list[Any]()
        self.offered: tuple[set[str], set[str]] = (set(), set())

    def _model(self, messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        self.offered = program_support.offered(info, messages)
        last = messages[-1].parts
        self.answers += [
            part.content
            for part in last
            if part.part_kind in ("tool-return", "retry-prompt") and part.tool_name
        ]
        if len(self.answers) >= len(self._programs):
            return ModelResponse(parts=[TextPart("done")])
        text = self._programs[len(self.answers)]
        return ModelResponse(
            parts=[ToolCallPart(program_support.PROGRAM, {"code": text})]
        )

    async def work(
        self,
        tools: Sequence[Tool[Any]],
        bounds: ProgramBounds | None = None,
        ports: HostPorts | None = None,
        budget: RunBudget | None = None,
        shared: LiveSharedBudget | None = None,
        **harness: Any,
    ) -> RunResult:
        plan = own_plan(
            model=FunctionModel(self._model),
            steps=("go",),
            toolsets=(FunctionToolset(list(tools)),) if tools else (),
            harness=own_harness(program=bounds or own_program(), **harness),
            budget=budget or own_budget(),
        )
        given: dict[str, Any] = {} if ports is None else {"ports": ports}
        return await run(
            RunRequest(task="go", **given), plan=plan, shared_execution=shared
        )


def _numbered(sent: list[int], **given: Any) -> Tool[Any]:
    """A tool ``put`` that keeps the numbers it was given."""

    async def put(number: int) -> int:
        """Keep a number."""
        sent.append(number)
        return number

    return Tool(put, **given)


# --- only programs ---


@pytest.mark.spec("MERISTEM-RUN-R037")
async def test_a_run_with_tools_offers_only_the_program() -> None:
    def steer() -> str:
        """Steers the run itself."""
        return "steered"

    sent: list[int] = []
    talk = _Talk("await put(number=3)")
    outside = Tool(steer, metadata=dict(OUTSIDE_PROGRAM))
    result = await talk.work([_numbered(sent), outside])
    assert (result.status, sent) == (RunStatus.COMPLETED, [3])
    outer, inner = talk.offered
    assert outer == {program_support.PROGRAM, "steer", "update_plan"}
    assert "put" in inner and "steer" not in inner


@pytest.mark.spec("MERISTEM-RUN-R037")
async def test_a_text_only_run_has_no_program(monkeypatch: pytest.MonkeyPatch) -> None:
    # It needs no worker either, so it runs where none can start.
    monkeypatch.setattr(program_worker, "worker_path", lambda: None)
    talk = _Talk()
    assert (await talk.work([])).status is RunStatus.COMPLETED
    assert talk.offered == ({"update_plan"}, set())


@pytest.mark.spec("MERISTEM-RUN-R037")
async def test_a_host_without_a_worker_is_refused_by_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(program_worker, "worker_path", lambda: None)
    sent: list[int] = []
    talk = _Talk("await put(number=3)")
    result = await talk.work([_numbered(sent)])
    assert (result.status, sent) == (RunStatus.FAILED, [])
    assert "PROGRAM_TOOL_UNAVAILABLE" in str(result.error)
    assert talk.offered == (set(), set())


# --- a call inside ---


@pytest.mark.spec("MERISTEM-RUN-R037.2")
async def test_a_call_that_waits_holds_only_its_line() -> None:
    said_yes, beside = asyncio.Event(), asyncio.Event()

    async def pay(amount: int) -> str:
        """Waits for a person."""
        await said_yes.wait()
        return f"paid {amount}"

    async def look() -> str:
        """Answers at once."""
        beside.set()
        return "seen"

    talk = _Talk(
        "import asyncio\n"
        "both = await asyncio.gather(pay(amount=5), look())\n"
        "[*both, await look()]"
    )
    # The wait is longer than the time of work that the program has.
    bounds = own_program(seconds=0.5)
    running = asyncio.create_task(talk.work([Tool(pay), Tool(look)], bounds))
    await asyncio.wait_for(beside.wait(), 20)
    await asyncio.sleep(1.2)
    assert not running.done()
    said_yes.set()
    assert (await running).status is RunStatus.COMPLETED
    assert talk.answers == [["paid 5", "seen", "seen"]]


@pytest.mark.spec("MERISTEM-RUN-R037.2")
async def test_a_stop_ends_a_waiting_program() -> None:
    waits, after = asyncio.Event(), []

    async def pay() -> None:
        """Waits for a person."""
        waits.set()
        await asyncio.Event().wait()

    talk = _Talk(
        "try:\n    await pay()\nexcept BaseException:\n    pass\nawait put(number=1)"
    )
    running = asyncio.create_task(talk.work([Tool(pay), _numbered(after)]))
    await asyncio.wait_for(waits.wait(), 20)
    running.cancel()
    with suppress(asyncio.CancelledError):
        assert (
            await asyncio.wait_for(running, 5)
        ).status is RunStatus.STOPPED_CANCELLED
    assert (after, talk.answers) == ([], [])


@pytest.mark.spec("MERISTEM-RUN-R037.2")
async def test_a_refused_call_is_an_error_value() -> None:
    sent: list[int] = []

    def forbidden() -> None:
        """Always refuses."""
        raise ModelRetry("no right for this")

    talk = _Talk(
        "try:\n    await forbidden()\n    said = ''\n"
        "except Exception as error:\n    said = str(error)\n"
        "[said, await put(number=1)]"
    )
    result = await talk.work([Tool(forbidden), _numbered(sent)])
    assert (result.status, sent) == (RunStatus.COMPLETED, [1])
    [[said, _]] = talk.answers
    assert "no right for this" in said


@pytest.mark.spec("MERISTEM-RUN-R037.2")
async def test_a_program_can_not_catch_the_end_of_the_run() -> None:
    sent: list[int] = []

    def broken() -> None:
        """Fails in the host."""
        raise PermissionError("the host ends this run")

    talk = _Talk(
        "try:\n    await broken()\nexcept Exception:\n    pass\nawait put(number=1)"
    )
    result = await talk.work([Tool(broken), _numbered(sent)])
    assert (result.status, sent, talk.answers) == (RunStatus.FAILED, [], [])
    assert "the host ends this run" in str(result.error)


@pytest.mark.spec("MERISTEM-RUN-R037.2")
async def test_a_program_gets_a_large_answer_whole() -> None:
    def rows_of() -> list[dict[str, int]]:
        """Many rows."""
        return [{"id": number} for number in range(5_000)]

    talk = _Talk("f = await rows_of()\n[len(f), f[-1]]", "await rows_of()")
    result = await talk.work([Tool(rows_of, metadata=READS)], tool_answer_chars=2_000)
    assert result.status is RunStatus.COMPLETED
    chosen, whole = talk.answers
    assert chosen == [5_000, {"id": 4_999}]
    # What the program itself answers stands in the talk, so that is kept instead.
    assert whole["whole"] is False


async def _told_of(*kinds: str) -> tuple[RunStatus, str, list[tuple[str, Any]]]:
    """The end of a run whose program calls one tool for each kind, and its events."""
    told: list[tuple[str, dict[str, Any]]] = []

    class Publisher:
        async def publish(self, kind: str, content: dict[str, Any]) -> None:
            told.append((kind, content))

    @asynccontextmanager
    async def opened(_request: Any) -> AsyncIterator[Publisher]:
        yield Publisher()

    def answer(kind: str) -> Any:
        """Answers in four ways."""
        if kind == "fails":
            raise ModelRetry("no such thing")
        if kind == "is lost":
            raise ConnectionError("no answer came")
        value = {"text": "z" * 5_000, "items": [1, 2, 3]}
        return {"ok": kind != "refuses", "result": {"value": value}}

    program = f"""
for kind in {list(kinds)}:
    await attempt(answer(kind=kind))
"""

    async def stream(messages: Any, _info: Any) -> AsyncIterator[Any]:
        if len(messages) > 1:
            yield "done"
            return
        sent = DeltaToolCall(
            program_support.PROGRAM, json.dumps({"code": program}), tool_call_id="p1"
        )
        yield {0: sent}

    plan = own_plan(
        model=FunctionModel(stream_function=stream),
        steps=("go",),
        toolsets=(FunctionToolset([answer]),),
    )
    ports = HostPorts(durable_run_events=opened)
    result = await run(RunRequest(task="go", ports=ports), plan=plan)
    return (
        result.status,
        program,
        [(kind, said) for kind, said in told if kind.startswith("tool_")],
    )


@pytest.mark.spec("MERISTEM-RUN-R037.2")
async def test_the_events_name_each_call_inside() -> None:
    status, program, calls = await _told_of("fine", "refuses", "fails")
    assert status is RunStatus.COMPLETED
    # The program stands around its calls, and each call around its own end.
    assert [(kind, said["tool_call_id"]) for kind, said in calls] == [
        ("tool_call", "p1"),
        *[
            (kind, f"p1__{n}")
            for n in (1, 2, 3)
            for kind in ("tool_call", "tool_result")
        ],
        ("tool_result", "p1"),
    ]
    assert json.loads(calls[0][1]["arguments"]) == {"code": program}
    inside = [said for _, said in calls[1:-1]]
    assert {said["parent_tool_call_id"] for said in inside} == {"p1"}
    assert {said["name"] for said in inside} == {"answer"}
    assert [said["seq"] for said in inside] == [1, 1, 2, 2, 3, 3]
    ends = ["running", "done", "running", "refused", "running", "failed"]
    assert [said["state"] for said in inside] == ends
    assert inside[0]["arguments"] == {"kind": "fine"}
    # An event shows the beginning of a large result and says that it is not whole.
    assert inside[1]["result"]["whole"] is False
    assert "no such thing" in inside[5]["result"]


@pytest.mark.spec("MERISTEM-RUN-R037.2")
async def test_the_event_of_a_call_says_how_many_rows_came() -> None:
    """Of the whole result, also when the event shows only its beginning."""
    _status, _program, calls = await _told_of("fine", "refuses")
    inside = [said for _, said in calls if "parent_tool_call_id" in said]
    assert [said.get("rows") for said in inside] == [None, 3, None, None]
    # A tool server puts its words beside the data; the data is what came.
    told = {"content": [{"text": "[]"}], "structuredContent": {"found": [1, 2]}}
    assert (rows_of(told), rows_of([]), rows_of({"a": "text"})) == (2, 0, None)


@pytest.mark.spec("MERISTEM-RUN-R037.2")
async def test_a_call_whose_answer_was_lost_reads_unclear() -> None:
    """Only a tool that asks for another try did nothing."""
    status, _program, calls = await _told_of("fine", "is lost")
    assert status is RunStatus.FAILED
    inside = [said["state"] for _, said in calls if "parent_tool_call_id" in said]
    assert inside == ["running", "done", "running", "unclear"]


# --- bounds and faults ---


@pytest.mark.spec("MERISTEM-RUN-R037.4")
async def test_an_endless_loop_ends_and_the_run_goes_on() -> None:
    sent: list[int] = []
    talk = _Talk("while True:\n    pass", "await put(number=2)")
    result = await talk.work([_numbered(sent)], own_program(seconds=0.3))
    assert (result.status, sent) == (RunStatus.COMPLETED, [2])
    assert "ran longer" in str(talk.answers[0])


@pytest.mark.spec("MERISTEM-RUN-R037.4")
async def test_memory_over_the_bound_ends_the_program_only() -> None:
    sent: list[int] = []
    talk = _Talk(
        "a = []\nwhile True:\n    a.append(chr(65) * 50000)", "await put(number=2)"
    )
    bounds = own_program(memory_bytes=32 * 1024 * 1024)
    await talk.work([_numbered(sent)], bounds)
    assert "memory limit exceeded" in str(talk.answers[0])
    assert "The variables are gone" in str(talk.answers[0])
    # What the first program held does not stand in the way of the next one.
    assert (sent, len(talk.answers)) == ([2], 2)


@pytest.mark.spec("MERISTEM-RUN-R037.4")
async def test_calls_over_the_bound_are_refused() -> None:
    sent: list[int] = []
    talk = _Talk("for n in range(9):\n    await put(number=n)")
    tool = _numbered(sent, metadata=READS)
    result = await talk.work([tool], own_program(calls=4))
    assert (result.status, sent) == (RunStatus.COMPLETED, [0, 1, 2, 3])
    assert "4" in str(talk.answers[0])


@pytest.mark.spec("MERISTEM-RUN-R037.4")
@pytest.mark.parametrize(
    ("answer", "kept"), [(None, 2), (2, 2), (5, 5)], ids=["no host", "no", "yes"]
)
async def test_over_the_bound_of_changes_a_person_is_asked_once(
    answer: int | None, kept: int
) -> None:
    sent: list[int] = []
    asked: list[tuple[str, int]] = []

    async def more(_program: str, tool: str, so_far: int) -> int:
        asked.append((tool, so_far))
        await asyncio.sleep(0)
        return answer or 0

    ports = HostPorts(more_changes=None if answer is None else more)
    # Several at once: one question, and no change goes before its answer.
    talk = _Talk(
        "import asyncio\nawait asyncio.gather(*[put(number=n) for n in range(5)])"
    )
    result = await talk.work([_numbered(sent)], own_program(changes=2), ports)
    assert result.status is RunStatus.COMPLETED
    assert sent == list(range(kept))
    if answer == 5:
        assert asked == [("put", 2)]
    else:
        assert "at most 2 calls that change something" in str(talk.answers[0])


@pytest.mark.spec("MERISTEM-RUN-R037.4")
async def test_the_calls_of_a_program_do_not_use_up_those_of_the_model() -> None:
    sent: list[int] = []
    talk = _Talk("for n in range(300):\n    await put(number=n)", "await put(number=1)")
    budget = own_budget(tool_calls_limit=2)
    result = await talk.work([_numbered(sent, metadata=READS)], budget=budget)
    assert (result.status, len(sent)) == (RunStatus.COMPLETED, 301)
    # The model sent two programs, and that is what its bound counts.
    assert result.usage["tool_calls"] == 2
    assert result.program_calls == {"program_reads": 301, "program_changes": 0}
    third = _Talk(*["await put(number=1)"] * 3)
    ended = await third.work([_numbered(sent)], budget=budget)
    assert ended.status is RunStatus.STOPPED_BUDGET
    assert "tool_calls_limit of 2" in str(ended.error)


@pytest.mark.spec("MERISTEM-RUN-R037.4")
@pytest.mark.parametrize("reads", [True, False])
async def test_a_run_that_spent_its_calls_goes_on_with_what_it_has(
    reads: bool,
) -> None:
    sent: list[int] = []
    other: list[int] = []
    talk = _Talk(
        "print(await many([lambda n=n: put(number=n) for n in range(5)]))",
        "await put(number=9)",
        "await look(number=7)",
    )
    look = Tool(
        _numbered(other).function, name="look", metadata={"read_only": not reads}
    )
    bounds = own_program(run_reads=3 if reads else 9, run_changes=9 if reads else 3)
    tool = _numbered(sent, metadata={"read_only": reads})
    result = await talk.work([tool, look], bounds)
    # The run ends by its model, and nothing beyond the bound was carried out.
    assert (result.status, sent) == (RunStatus.COMPLETED, [0, 1, 2])
    first, second, third = map(str, talk.answers)
    assert first.count("PROGRAM_CALLS_SPENT") == 2 and "[0, 1, 2," in first
    assert "PROGRAM_CALLS_SPENT: put was not sent" in second
    # Reads and changes are counted apart.
    assert (third, other) == ("7", [7])


@pytest.mark.spec("MERISTEM-RUN-R037.4")
async def test_a_tree_of_runs_has_one_count() -> None:
    sent: list[int] = []
    budget = own_budget(total_tokens_limit=10**6)
    clock = asyncio.get_running_loop().time
    shared = LiveSharedBudget(budget, deadline=clock() + 60)
    program = "await many([lambda n=n: put(number=n) for n in range(4)])"
    results = [
        await _Talk(program).work(
            [_numbered(sent)],
            own_program(run_changes=6),
            budget=budget,
            shared=shared,
        )
        for _ in range(2)
    ]
    assert len(sent) == 6
    assert [r.program_calls["program_changes"] for r in results] == [4, 2]
    assert shared.inside.changes == 6


@pytest.mark.spec("MERISTEM-RUN-R037.4")
async def test_only_what_reads_for_certain_is_no_change() -> None:
    sent: list[int] = []

    async def effect(tool: str, args: Any) -> Literal["read"] | None:
        return "read" if args["number"] < 3 else None

    talk = _Talk("for n in range(9):\n    await put(number=n)")
    ports = HostPorts(call_effect=effect)
    await talk.work([_numbered(sent)], own_program(changes=2), ports)
    # What the host does not know counts as a change.
    assert sent == [0, 1, 2, 3, 4]


@pytest.mark.spec("MERISTEM-RUN-R037.4")
async def test_a_call_with_its_own_question_is_not_covered_by_more() -> None:
    sent: list[int] = []
    asked: list[int] = []

    async def more(_program: str, _tool: str, so_far: int) -> int:
        asked.append(so_far)
        return so_far

    talk = _Talk("for n in range(5):\n    await put(number=n)")

    async def effect(_tool: str, args: Any) -> Literal["single", "change"]:
        return "single" if args["number"] < 4 else "change"

    ports = HostPorts(call_effect=effect, more_changes=more)
    result = await talk.work([_numbered(sent)], own_program(changes=1), ports)
    # Each one is asked about in the call itself, so the bound does not count it.
    assert (sent, asked) == ([0, 1, 2, 3, 4], [])
    assert result.program_calls["program_changes"] == 5


@pytest.mark.spec("MERISTEM-RUN-R037.4")
@pytest.mark.parametrize(
    ("line", "helps"),
    [
        ("await puts(number=1)", ["puts", "Nearest: put", "number: int"]),
        ("await put(nmber=1)", ["nmber"]),
        ("await put(number='x')", ["int"]),
        ("(await put(number=7)).foo", ["foo"]),
        ("def (", ["invalid-syntax", "main.py:2"]),
    ],
)
async def test_a_wrong_name_names_the_right_form_before_anything_runs(
    line: str, helps: list[str]
) -> None:
    sent: list[int] = []
    talk = _Talk(f"await put(number=100)\n{line}", "await put(number=2)")
    result = await talk.work([_numbered(sent)])
    assert result.status is RunStatus.COMPLETED
    for text in helps:
        assert text in str(talk.answers[0])
    assert sent == [2]


@pytest.mark.spec("MERISTEM-RUN-R037.4")
async def test_a_tool_that_is_handed_on_as_a_value_gets_the_right_form() -> None:
    sent: list[int] = []
    talk = _Talk("f = put\nawait f(number=1)")
    await talk.work([_numbered(sent)])
    assert "write `lambda: put(...)`" in str(talk.answers[0])
    assert sent == []


@pytest.mark.spec("MERISTEM-RUN-R037.4")
async def test_a_wrong_field_is_answered_with_the_shape_and_no_value() -> None:
    def person() -> Any:
        """A person."""
        return {"name": "secret-value", "mail": {"home": "secret-value"}}

    talk = _Talk("p = await person()\np['nam']")
    await talk.work([Tool(person)])
    said = str(talk.answers[0])
    assert "person answered: {'name': 'str', 'mail': {'home': 'str'}}" in said
    assert "secret-value" not in said


@pytest.mark.spec("MERISTEM-RUN-R037.4")
async def test_printed_text_over_the_bound_is_cut() -> None:
    sent: list[int] = []
    talk = _Talk("print('y' * 9000)\nawait put(number=1)")
    await talk.work([_numbered(sent)], own_program(printed_chars=1_000))
    [answer] = talk.answers
    assert "8001 characters left out" in answer["output"]
    assert len(answer["output"]) < 1_100


@pytest.mark.spec("MERISTEM-RUN-R037.4")
async def test_programs_with_faults_end_the_run_at_their_bound() -> None:
    sent: list[int] = []
    talk = _Talk(*[f"await put(wrong{n}=1)" for n in range(20)])
    result = await talk.work([_numbered(sent)], own_program(faults=3))
    assert (result.status, sent) == (RunStatus.FAILED, [])
    assert len(talk.answers) == 3
