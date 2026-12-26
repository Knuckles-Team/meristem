"""What a scripted model sends to use a tool: a program with one call.

A run gives the model one tool, and every tool of the run is a function inside
(MERISTEM-RUN-R037).
"""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Mapping
from typing import Any

from pydantic_ai.messages import ToolCallPart, UserPromptPart
from pydantic_ai.models.function import AgentInfo, DeltaToolCall

from meristem.harness.program_tool import ProgramCalls
from meristem.runtime.program_pool import ClosedSession, ProgramWorkers, workers_of

PROGRAM = "run_code"


class WorkOutside:
    """Whether a worker process works at this moment, which an event loop can not see.

    That is while a worker is looked at, runs a program or ends, except while a program only
    waits for a tool: that work happens in the loop.
    """

    def __init__(self, monkeypatch: Any) -> None:
        self._parts: dict[object, int] = {}
        follow, run = ProgramCalls._followed, ProgramCalls._run
        require, close = ProgramWorkers.require, ClosedSession.__aexit__

        async def followed(calls: Any, program: Any, *rest: Any) -> Any:
            self._parts[program.call_id] += 1
            try:
                return await follow(calls, program, *rest)
            finally:
                self._parts[program.call_id] -= 1

        async def ran(calls: Any, ctx: Any, call: Any, *rest: Any) -> Any:
            return await self._outside(call.tool_call_id, run(calls, ctx, call, *rest))

        async def required(workers: Any, layers: Any) -> None:
            await self._outside(object(), require(workers, layers))

        async def closed(session: Any, *error: Any) -> None:
            await self._outside(object(), close(session, *error))

        monkeypatch.setattr(ClosedSession, "__aexit__", closed)
        monkeypatch.setattr(ProgramCalls, "_followed", followed)
        monkeypatch.setattr(ProgramCalls, "_run", ran)
        monkeypatch.setattr(ProgramWorkers, "require", required)

    async def _outside(self, part: object, work: Awaitable[Any]) -> Any:
        self._parts[part] = 0
        try:
            return await work
        finally:
            del self._parts[part]

    def __bool__(self) -> bool:
        return 0 in self._parts.values()


def code(tool: str, args: Mapping[str, Any] | str | None = None) -> str:
    """One call of ``tool``, whose answer is the answer of the program."""
    given = json.loads(args) if isinstance(args, str) else dict(args or {})
    return f"await {tool}({', '.join(f'{name}={value!r}' for name, value in given.items())})"


def call(
    tool: str, args: Mapping[str, Any] | str | None = None, **part: Any
) -> ToolCallPart:
    """A program that calls ``tool`` once."""
    return ToolCallPart(PROGRAM, {"code": code(tool, args)}, **part)


def calls(*wanted: tuple[str, Mapping[str, Any]], **part: Any) -> ToolCallPart:
    """One program that calls several tools one after the other and gives all answers."""
    listed = ", ".join(code(tool, args) for tool, args in wanted)
    return ToolCallPart(PROGRAM, {"code": f"[{listed}]"}, **part)


def together(*wanted: tuple[str, Mapping[str, Any]], **part: Any) -> ToolCallPart:
    """One program that sends all calls at the same time."""
    listed = ", ".join(code(tool, args).removeprefix("await ") for tool, args in wanted)
    text = f"import asyncio\nawait asyncio.gather({listed})"
    return ToolCallPart(PROGRAM, {"code": text}, **part)


async def ready_workers(ports: Any, ready: int) -> None:
    """Start workers ahead, as a host does, so that no test measures their start."""
    workers = workers_of(ports)
    await workers.require(())
    await workers.start(ready=ready, most=4 * ready)


def streamed(
    tool: str, args: Mapping[str, Any] | str | None = None, **part: Any
) -> DeltaToolCall:
    """The same as :func:`call`, for a model that streams."""
    return DeltaToolCall(PROGRAM, json.dumps({"code": code(tool, args)}), **part)


def offered(info: AgentInfo, messages: Any = ()) -> tuple[set[str], set[str]]:
    """The tools of a request, and the functions that a program can call.

    A list of functions that changed during the run stands in ``messages``.
    """
    parts = [part for each in messages for part in each.parts]
    told = [part.content for part in parts if isinstance(part, UserPromptPart)]
    changed = [text for text in told if "<context_diff id=" in str(text)]
    inside = set(re.findall(r"^(?:async )?def (\w+)\(", info.instructions or "", re.M))
    for text in map(str, changed):
        inside |= set(re.findall(r"^\+(?:async )?def (\w+)\(", text, re.M))
        inside -= set(re.findall(r"^-(?:async )?def (\w+)\(", text, re.M))
    return {tool.name for tool in info.function_tools}, inside
