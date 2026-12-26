"""A program that was cut off is not run again (MERISTEM-RUN-R037.3)."""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import AsyncGenerator, Callable, Mapping
from typing import Any

import program_support
import pytest
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.tools import Tool
from pydantic_ai.toolsets import FunctionToolset

from meristem.graph import RunPlan, RunRequest, iterate_run
from meristem.graph.state import DependencyPlan, HarnessConfig, RunBudget, RunTask
from meristem.harness.program_bounds import ProgramBounds
from meristem.host_ports import CallParked, CutOffCall, CutOffEnd, HostPorts

pytestmark = pytest.mark.spec("MERISTEM-RUN-R037.3")


class Desk:
    """The tools of a host, and what really happened."""

    def __init__(self) -> None:
        self.done: list[str] = []
        self.hangs = asyncio.Event()
        #: What stands at the names whose call does not come back.
        self.stuck: dict[str, Callable[[], Any]] = {}
        #: What a new release of the tool ``send`` says of itself.
        self.changed: dict[str, Any] = {}

    async def send(self, to: str) -> str:
        """Send a letter."""
        if to in self.stuck:
            await self.stuck[to]()
        self.done.append(to)
        return f"sent to {to}"

    async def look(self, at: str) -> str:
        """Look something up."""
        return f"saw {at}"

    async def forever(self) -> None:
        self.hangs.set()
        await asyncio.Event().wait()

    def build_toolset(self, _names: list[str], _toolset_id: str) -> Any:
        """The native tools, as a host gives them to a run that it keeps."""
        return FunctionToolset(
            [
                Tool(self.send, **self.changed),
                Tool(self.look, metadata={"read_only": True}),
            ]
        )


class Host:
    """A host that keeps the checkpoint of one run and knows its waiting calls."""

    def __init__(self, desk: Desk) -> None:
        self.desk, self.content = desk, None
        self.saves = 0
        self.asked: list[CutOffCall] = []
        self.answer: CutOffEnd | None = None

    admission_identity = "admitted"

    async def restore(self) -> str | None:
        return self.content

    async def save(self, content: str) -> None:
        self.content = content  # type: ignore[assignment]
        self.saves += 1

    async def became(self, call: CutOffCall) -> CutOffEnd:
        self.asked.append(call)
        if self.answer is not None:
            return self.answer
        if call.waited:
            return CutOffEnd("done", await self.desk.send(**call.arguments))
        return CutOffEnd("unclear")

    @property
    def ports(self) -> HostPorts:
        @contextlib.asynccontextmanager
        async def scope(_request: Any, _plan: Any) -> AsyncGenerator[Host]:
            yield self

        return HostPorts(
            checkpoint_store=scope, cut_off_calls=self.became, native=self.desk
        )


def _model(*programs: str, read: list[str]) -> FunctionModel:
    """Sends these programs in turn; ``read`` gets each answer to a program."""
    left = list(programs)

    def work(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        for part in messages[-1].parts:
            if part.part_kind in ("tool-return", "retry-prompt"):
                content: Any = part.content  # type: ignore[union-attr]
                read.append(
                    content if isinstance(content, str) else json.dumps(content)
                )
        if not left:
            return ModelResponse(parts=[TextPart("done")])
        call = ToolCallPart(program_support.PROGRAM, {"code": left.pop(0)})
        return ModelResponse(parts=[call])

    return FunctionModel(work, model_name="scripted")


async def _go(
    host: Host,
    *programs: str,
    read: list[str] | None = None,
    ports: HostPorts | None = None,
    **plan: Any,
) -> dict[str, Any]:
    """Drive the run of ``host`` to its last event."""
    given = {"steps": ("go",), "tool_names": ("send", "look"), **plan}
    model = _model(*programs, read=[] if read is None else read)
    last: dict[str, Any] = {}
    request = RunRequest(task="go", run_id="r1", ports=ports or host.ports)
    async for last in iterate_run(request, plan=RunPlan(model=model, **given)):
        pass
    return last


async def _killed(host: Host, program: str, **plan: Any) -> None:
    """Stop the process of the run while a call of ``program`` is on its way."""
    running = asyncio.create_task(_go(host, program, **plan))
    await asyncio.wait_for(host.desk.hangs.wait(), 5)
    kept = host.content
    running.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await running
    host.content = kept


CUT = """
print("began")
seen = await look(at="desk")
await send(to="ann")
await send(to="bob")
await send(to="cid")
"""


async def test_a_resumed_run_gets_the_done_and_the_unclear_calls() -> None:
    desk = Desk()
    host = Host(desk)
    desk.stuck["bob"] = desk.forever
    await _killed(host, CUT)
    desk.stuck.clear()
    read: list[str] = []
    last = await _go(host, read=read)
    assert (last["type"], last["result"]["output"]) == ("graph_complete", "done")
    [told] = [json.loads(one) for one in read]
    assert [one["tool"] for one in told["done"]] == ["look", "send"]
    assert told["done"][1] == {
        "tool": "send",
        "arguments": {"to": "ann"},
        "result": "sent to ann",
    }
    assert [one["arguments"] for one in told["unclear"]] == [{"to": "bob"}]
    assert "cid" not in str(told) and told["printed"] == "began\n"
    # Nothing was sent again, and the use before the stop still counts.
    assert desk.done == ["ann"]
    assert [call.call_id.rpartition("__")[2] for call in host.asked] == ["3"]
    assert last["result"]["usage"]["requests"] == 2
    assert last["result"]["program_calls"]["program_changes"] == 2


async def test_only_a_change_makes_a_program_save() -> None:
    host = Host(Desk())
    await _go(host, "for n in range(9):\n    await look(at=str(n))")
    reading, host.saves = host.saves, 0
    host.content = None
    await _go(host, 'await send(to="ann")')
    assert host.saves == reading + 2


async def test_a_change_that_can_not_be_noted_is_not_sent() -> None:
    desk = Desk()

    class Full(Host):
        async def save(self, content: str) -> None:
            if json.loads(content)["programs"]:
                raise OSError("no room")
            await super().save(content)

    last = await _go(Full(desk), 'await send(to="ann")')
    assert (last["type"], desk.done) == ("error", [])


async def test_calls_side_by_side_keep_their_own_ends() -> None:
    desk = Desk()
    host = Host(desk)
    desk.stuck["bob"] = desk.forever
    names = ", ".join(f'send(to="{name}")' for name in ("bob", "ann", "cid"))
    running = asyncio.create_task(
        _go(host, f"import asyncio\nawait asyncio.gather({names})")
    )
    while desk.done != ["ann", "cid"] or host.saves < 6:
        await asyncio.sleep(0.01)
    kept = host.content
    running.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await running
    host.content = kept
    read: list[str] = []
    await _go(host, read=read)
    told = json.loads(read[0])
    assert [one["arguments"]["to"] for one in told["done"]] == ["ann", "cid"]
    assert [one["arguments"]["to"] for one in told["unclear"]] == ["bob"]


async def _parks() -> None:
    raise CallParked("question-1")


async def test_a_parked_call_is_sent_once_after_the_yes() -> None:
    desk = Desk()
    host = Host(desk)
    desk.stuck["bob"] = _parks
    last = await _go(host, CUT)
    assert (last["type"], last["reference"]) == ("run_parked", "question-1")
    assert last["result"]["status"] == "running"
    # Nobody answered yet: the run parks again and sends nothing.
    host.answer = CutOffEnd("waits", reference="question-1")
    assert (await _go(host))["type"] == "run_parked"
    assert desk.done == ["ann"]
    # The yes: the host sends it once, and the model reads its result.
    host.answer = None
    desk.stuck.clear()
    read: list[str] = []
    assert (await _go(host, read=read))["type"] == "graph_complete"
    told = json.loads(read[0])
    assert [
        one["arguments"]["to"] for one in told["done"] if "to" in one["arguments"]
    ] == [
        "ann",
        "bob",
    ]
    assert "unclear" not in told and desk.done == ["ann", "bob"]
    assert all(call.waited for call in host.asked)


async def test_a_program_can_not_go_on_after_a_parked_call() -> None:
    desk = Desk()
    desk.stuck["bob"] = _parks
    around = 'try:\n    await send(to="bob")\nexcept Exception:\n    pass\n'
    last = await _go(Host(desk), f'{around}await send(to="cid")')
    assert last["type"] == "run_parked" and desk.done == [], last


async def test_the_question_for_more_changes_can_wait_too() -> None:
    desk = Desk()
    host = Host(desk)

    async def more(_program: str, _tool: str, _sent: int) -> int:
        raise CallParked("question-2")

    ports = host.ports
    ports.more_changes = more
    program = "for n in range(3):\n    await send(to=str(n))"
    bounds = HarnessConfig(program=ProgramBounds(changes=2))
    assert (await _go(host, program, ports=ports, harness=bounds))["type"] == (
        "run_parked"
    )
    read: list[str] = []
    await _go(host, read=read, harness=bounds)
    told = json.loads(read[0])
    assert (len(told["done"]), told["not_sent"][0]["arguments"]) == (2, {"to": "2"})
    assert desk.done == ["0", "1"] and host.asked == []


async def test_a_no_after_the_stop_carries_out_nothing() -> None:
    desk = Desk()
    host = Host(desk)
    desk.stuck["bob"] = _parks
    await _go(host, CUT)
    host.answer = CutOffEnd("refused", "The person said no.")
    read: list[str] = []
    await _go(host, read=read)
    told = json.loads(read[0])
    assert told["refused_or_failed"][0]["result"] == "The person said no."
    assert desk.done == ["ann"]


async def test_a_call_that_is_cut_off_while_the_host_sends_it_is_not_sent_again() -> (
    None
):
    desk = Desk()
    host = Host(desk)
    desk.stuck["bob"] = _parks
    await _go(host, CUT)
    desk.stuck["bob"] = desk.forever
    running = asyncio.create_task(_go(host))
    await asyncio.wait_for(desk.hangs.wait(), 5)
    running.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await running
    desk.stuck.clear()
    host.asked.clear()
    read: list[str] = []
    await _go(host, read=read)
    assert [call.waited for call in host.asked] == [False]
    assert json.loads(read[0])["unclear"][0]["arguments"] == {"to": "bob"}
    assert desk.done == ["ann"]


async def test_an_equal_change_after_a_restart_is_answered_first() -> None:
    desk = Desk()
    host = Host(desk)
    desk.stuck["bob"] = desk.forever
    await _killed(host, CUT)
    desk.stuck.clear()
    read: list[str] = []
    again = ('await send(to="ann")', 'await send(to="bob")', 'await send(to="ann")')
    await _go(host, *again, read=read)
    assert "is done already" in read[1] and "sent to ann" in read[1]
    assert "its end is not known" in read[2]
    # Asked once more it is a new call.
    assert read[3] == "sent to ann" and desk.done == ["ann", "ann"]


async def test_a_second_restart_still_knows_what_was_done() -> None:
    desk = Desk()
    host = Host(desk)
    desk.stuck["bob"] = desk.forever
    await _killed(host, CUT)
    desk.hangs.clear()
    desk.stuck = {"dan": desk.forever}
    await _killed(host, 'await send(to="dan")')
    desk.stuck.clear()
    read: list[str] = []
    await _go(host, 'await send(to="ann")', read=read)
    assert "is done already" in read[1] and desk.done == ["ann"]


@pytest.mark.parametrize(
    "changed", [{"name": "post"}, {"description": "Send a letter by air."}]
)
async def test_a_changed_tool_refuses_the_resume(changed: Mapping[str, str]) -> None:
    desk = Desk()
    host = Host(desk)
    desk.stuck["bob"] = desk.forever
    await _killed(host, CUT)
    read: list[str] = []
    desk.changed = dict(changed)
    last = await _go(host, read=read)
    assert last["type"] == "error" and "CHECKPOINT_UNAVAILABLE" in last["error"]
    assert "send" in last["error"] and read == [] and desk.done == ["ann"]


async def test_a_changed_model_refuses_the_resume() -> None:
    desk = Desk()
    host = Host(desk)
    desk.stuck["bob"] = desk.forever
    await _killed(host, CUT)
    last = await _go(host, steps=("another task",))
    assert "binding differs" in last["error"] and host.asked == []


async def test_a_run_that_nothing_keeps_can_not_be_parked() -> None:
    desk = Desk()
    desk.stuck["bob"] = _parks
    model = _model(CUT, read=[])
    plan = RunPlan(model=model, steps=("go",), tool_names=("send", "look"))
    request = RunRequest(task="go", ports=HostPorts(native=desk))
    events = [event async for event in iterate_run(request, plan=plan)]
    assert events[-1]["type"] == "error"
    assert "nothing keeps this run" in events[-1]["error"]


async def test_steps_beside_a_parked_one_go_on_after_the_yes() -> None:
    """The step that waits sends its call, and the one beside it begins anew."""
    desk = Desk()
    host = Host(desk)
    desk.stuck["bob"] = _parks
    asked: list[str] = []
    parked = asyncio.Event()

    async def work(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        first = str(messages[0].parts[-1].content)  # type: ignore[union-attr]
        name = first.split()[0]
        asked.append(name)
        if name == "letters" and len(messages) == 1:
            code = 'await send(to="ann")\nawait send(to="bob")'
            return ModelResponse(
                parts=[ToolCallPart(program_support.PROGRAM, {"code": code})]
            )
        if name == "other" and not parked.is_set():
            await asyncio.Event().wait()
        return ModelResponse(parts=[TextPart(f"{name} done")])

    graph = DependencyPlan(
        (
            RunTask("a", "letters go"),
            RunTask("b", "other go"),
            RunTask("end", "last go", ("a", "b")),
        ),
        "end",
        3,
        "plan:parked",
    )

    async def go() -> dict[str, Any]:
        last: dict[str, Any] = {}
        plan = RunPlan(
            model=FunctionModel(work, model_name="scripted"),
            dependency_plan=graph,
            tool_names=("send", "look"),
            budget=RunBudget(max_concurrent_requests=2),
        )
        request = RunRequest(task="go", run_id="r1", ports=host.ports)
        async for last in iterate_run(request, plan=plan):
            pass
        return last

    assert (await go())["type"] == "run_parked"
    parked.set()
    desk.stuck.clear()
    last = await go()
    assert last["result"]["output"] == "last done", last
    assert desk.done == ["ann", "bob"]
