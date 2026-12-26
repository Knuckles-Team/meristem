"""Every tool of a run is a function inside of one program tool (MERISTEM-RUN-R037).

The model writes a short program, and the program calls the tools. What a tool answers stays
in the program until its last line gives the part that matters, so the talk stays small.
The tool and the interpreter are those of the harness library. Here is what the run adds:
the closed worker, the bounds, the record of each call inside, and faults that can be
corrected in one turn.
"""

from __future__ import annotations

import asyncio
import difflib
import re
from collections.abc import Awaitable, Callable, Mapping
from contextlib import nullcontext
from dataclasses import dataclass, field, replace
from typing import Any

from pydantic_ai import RunContext
from pydantic_ai.capabilities import AbstractCapability, WrapToolExecuteHandler
from pydantic_ai.exceptions import ModelRetry, ToolRetryError
from pydantic_ai.messages import ToolCallPart, ToolReturn
from pydantic_ai.tools import ToolDefinition
from pydantic_ai.toolsets import AbstractToolset, ToolsetTool, WrapperToolset
from pydantic_ai_harness import CodeMode
from pydantic_core import to_jsonable_python

from meristem.harness.program_bounds import PROGRAM_TOOL, ProgramBounds
from meristem.harness.program_calls import (
    INSIDE,
    InsideCount,
    OpenPrograms,
    Program,
    ShownCall,
    ending_of,
    shape_of,
    shown,
)
from meristem.harness.program_helpers import (
    HELPER_NAMES,
    HELPER_TEXT,
    HELPER_TYPES,
    HELPERS,
)
from meristem.runtime.program_pool import (
    ProgramToolUnavailable,
    ProgramWorkers,
    RunWorkers,
    Waits,
)

__all__ = [
    "ProgramCalls",
    "program_tool",
]

Show = Callable[[ShownCall], Awaitable[None]]
#: Whether a call only reads; ``None`` when the host does not know.
ReadsOnly = Callable[[str, Mapping[str, Any]], bool | None]
#: Asked when a program is at its bound of changes: the program, the tool of the next one
#: and how many it sent. The answer is the new bound; no more than before means no.
MoreChanges = Callable[[str, str, int], Awaitable[int]]


@dataclass
class ProgramCalls(AbstractCapability[Any]):
    """Judges and shows the calls inside of programs, and explains a fault."""

    bounds: ProgramBounds
    programs: OpenPrograms
    inside: InsideCount
    show: Show | None = None
    reads_only: ReadsOnly | None = None
    more_changes: MoreChanges | None = None
    _order: asyncio.Lock = field(default_factory=asyncio.Lock, init=False)

    def get_instructions(self) -> str:
        """The ready functions, for the model."""
        return HELPER_TEXT

    async def wrap_tool_execute(
        self,
        ctx: RunContext[Any],
        *,
        call: ToolCallPart,
        tool_def: ToolDefinition,
        args: dict[str, Any],
        handler: WrapToolExecuteHandler,
    ) -> Any:
        """Open a program, or follow one call inside of it."""
        if tool_def.name == PROGRAM_TOOL:
            return await self._run(ctx, call, args, handler)
        program = self.programs.around(ctx)
        if program is None:
            return await handler(args)
        if program.ended is not None:
            raise program.ended
        if self._only_reads(tool_def, args):
            self.inside.take(call.tool_name, self.bounds, reads=True)
        else:
            await self._count_change(program, call.tool_name)
        try:
            result = await self._followed(program, call, args, handler)
            program.counted += 1
            return result
        except (ModelRetry, ToolRetryError):
            raise
        except Exception as error:
            # What ends a run outside of a program ends it inside too: the interpreter
            # would make an error of it that the program can catch.
            program.ended = program.ended or error
            raise

    async def _run(
        self,
        ctx: RunContext[Any],
        call: ToolCallPart,
        args: dict[str, Any],
        handler: WrapToolExecuteHandler,
    ) -> Any:
        if ctx.run_id in self.programs.full:
            self.programs.full.discard(ctx.run_id)
            args = {**args, "restart": True}
        with self.programs.opened(ctx, call, self.bounds.changes) as program:
            try:
                try:
                    answer = await handler(args)
                finally:
                    # The bound of the model's calls counts the program alone.
                    ctx.usage.tool_calls -= program.counted
            except (ModelRetry, ToolRetryError) as fault:
                if (unavailable := _no_worker(fault)) is not None:
                    # Another program would meet the same, so the run ends by name.
                    raise unavailable from None
                if program.ended is not None:
                    raise program.ended from None
                if program.fault is not None:
                    self.programs.faults[call.tool_call_id] = program.fault
                text = _cut(_said(fault), self.bounds.printed_chars)
                advice = _advice(text, _functions(ctx), program.shapes)
                if _FULL in text:
                    # What filled the memory is still held, so no later program could run.
                    self.programs.full.add(ctx.run_id)
                    advice += "\n\nThe variables are gone. Hold less at the same time."
                raise _again(fault, text + advice) from None
            if program.ended is not None:
                # The program caught the end of the run as an error; it stays the end.
                raise program.ended
        return _slim(answer, self.bounds.printed_chars)

    async def _count_change(self, program: Program, tool: str) -> None:
        """Count a change; at the bound the program waits, and the host is asked once."""
        async with program.asking:
            if program.changes >= program.allowed and self.more_changes is not None:
                program.allowed = await self.more_changes(
                    program.call_id, tool, program.changes
                )
            if program.changes >= program.allowed:
                raise RuntimeError(
                    f"{tool} was not sent: this program may send at most "
                    f"{program.allowed} calls that change something"
                )
            self.inside.take(tool, self.bounds, reads=False)
            program.changes += 1

    async def _followed(
        self,
        program: Program,
        call: ToolCallPart,
        args: dict[str, Any],
        handler: WrapToolExecuteHandler,
    ) -> Any:
        program.called[call.tool_name] = None
        begun = ShownCall.begun(program, call, args)
        await self._tell(begun)
        try:
            result = await handler(args)
        except Exception as error:
            program.fault = (call.tool_name, str(error))
            await self._tell(replace(begun, state="failed", result=shown(str(error))))
            raise
        plain = result.return_value if isinstance(result, ToolReturn) else result
        program.shapes[call.tool_name] = shape_of(
            to_jsonable_python(plain, fallback=str)
        )
        await self._tell(replace(begun, state=ending_of(plain), result=shown(plain)))
        return result

    def _only_reads(self, tool_def: ToolDefinition, args: Mapping[str, Any]) -> bool:
        said = None
        if self.reads_only is not None:
            said = self.reads_only(tool_def.name, args)
        if said is None:
            said = (tool_def.metadata or {}).get("read_only")
        return said is True

    async def _tell(self, call: ShownCall) -> None:
        if self.show is not None:
            async with self._order:
                await self.show(call)


def _no_worker(fault: BaseException | None) -> ProgramToolUnavailable | None:
    while fault is not None and not isinstance(fault, ProgramToolUnavailable):
        fault = fault.__cause__
    return fault


def _said(fault: ModelRetry | ToolRetryError) -> str:
    if isinstance(fault, ToolRetryError):
        return str(fault.tool_retry.content)
    return fault.message


def _again(fault: ModelRetry | ToolRetryError, text: str) -> Exception:
    """The same fault with another text; the count of its attempts stays."""
    if isinstance(fault, ToolRetryError):
        return ToolRetryError(replace(fault.tool_retry, content=text))
    return ModelRetry(text)


def _cut(text: str, most: int) -> str:
    if len(text) <= most:
        return text
    half = most // 2
    return f"{text[:half]}\n[{len(text) - most} characters left out]\n{text[-half:]}"


def _slim(result: Any, printed_chars: int) -> Any:
    """The answer for the model: printed text within its bound, and no second copy.

    The library adds all results of the calls as metadata. The record has them already,
    and the stored talk would hold them for good.
    """
    if not isinstance(result, ToolReturn):
        return result
    value = result.return_value
    if isinstance(value, dict) and isinstance(value.get("output"), str):
        value = {**value, "output": _cut(value["output"], printed_chars)}
    return ToolReturn(value, content=result.content, metadata={"code_mode": True})


_FULL = "MemoryError: memory limit exceeded"
_UNKNOWN_NAME = re.compile(r"Name `(\w+)` used when not defined")
_UNKNOWN_FUNCTION = re.compile(r"Unknown function: (\w+)")
_AS_VALUE = re.compile(r"NameError: name '(\w+)' is not defined")
_SHAPE_FAULTS = ("KeyError", "TypeError", "IndexError", "AttributeError")


def _functions(ctx: RunContext[Any]) -> dict[str, ToolDefinition]:
    """The functions that the program could call."""
    tools = None if ctx.tool_manager is None else ctx.tool_manager.tools
    return dict(getattr((tools or {}).get(PROGRAM_TOOL), "callable_defs", {}))


def _advice(
    fault: str, functions: Mapping[str, ToolDefinition], shapes: Mapping[str, Any]
) -> str:
    """What the model needs to correct ``fault`` at once: right names and shapes."""
    lines = []
    for name in dict.fromkeys(
        [*_UNKNOWN_NAME.findall(fault), *_UNKNOWN_FUNCTION.findall(fault)]
    ):
        near = difflib.get_close_matches(name, [*functions, *HELPER_NAMES], 3, 0.5)
        if near:
            lines.append(f"There is no `{name}`. Nearest: {', '.join(near)}.")
            lines += [
                functions[each].render_signature("...", is_async=True)
                for each in near[:1]
                if each in functions
            ]
    lines += [
        f"`{name}` can only be called. To hand it on, write `lambda: {name}(...)`."
        for name in dict.fromkeys(_AS_VALUE.findall(fault))
        if name in functions
    ]
    if shapes and any(kind in fault for kind in _SHAPE_FAULTS):
        lines += [f"{tool} answered: {shape}" for tool, shape in shapes.items()]
    return "\n\n" + "\n".join(lines) if lines else ""


class _Inside(WrapperToolset[Any]):
    """Marks what a program calls, and keeps it out of the bound for the model's calls.

    That bound counts what the model asked for. One program does the work of many such
    calls, so the calls inside have their own count, see :class:`InsideCount`.
    """

    async def call_tool(
        self,
        name: str,
        tool_args: dict[str, Any],
        ctx: RunContext[Any],
        tool: ToolsetTool[Any],
    ) -> Any:
        if name == PROGRAM_TOOL:
            limits = ctx.usage_limits
            ctx = replace(
                ctx,
                usage_limits=limits and replace(limits, tool_calls_limit=None),
                metadata={**(ctx.metadata or {}), INSIDE: ctx.tool_call_id},
            )
        return await super().call_tool(name, tool_args, ctx, tool)


class _Programs(CodeMode[Any]):
    """The program tool of the library with our mark around it."""

    def get_wrapper_toolset(
        self, toolset: AbstractToolset[Any]
    ) -> AbstractToolset[Any] | None:
        inner = super().get_wrapper_toolset(toolset)
        return None if inner is None else _Inside(inner)


def _goes_inside(ctx: RunContext[Any], tool_def: ToolDefinition) -> bool:
    return not (tool_def.metadata or {}).get("outside_program", False)


def program_tool(
    bounds: ProgramBounds,
    workers: ProgramWorkers,
    programs: OpenPrograms,
    inside: InsideCount,
    *,
    show: Show | None = None,
    reads_only: ReadsOnly | None = None,
    more_changes: MoreChanges | None = None,
    waits: Waits = nullcontext,
) -> list[AbstractCapability[Any]]:
    """The program tool of one run, with what the run adds to it."""

    def pool() -> Any:
        return RunWorkers(workers, HELPERS, HELPER_TYPES, waits)

    return [
        _Programs(
            tools=_goes_inside,
            max_retries=bounds.faults,
            max_tool_calls=bounds.calls,
            resource_limits={
                "max_duration_secs": bounds.seconds,
                "max_memory": bounds.memory_bytes,
                "max_suspensions": 10 * bounds.calls,
            },
            monty_sandbox=pool,
        ),
        ProgramCalls(bounds, programs, inside, show, reads_only, more_changes),
    ]
