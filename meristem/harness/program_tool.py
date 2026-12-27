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
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from functools import partial
from typing import Any

from pydantic_ai import RunContext
from pydantic_ai.capabilities import AbstractCapability, WrapToolExecuteHandler
from pydantic_ai.exceptions import ModelRetry, ToolRetryError
from pydantic_ai.messages import ToolCallPart, ToolReturn
from pydantic_ai.models import ModelRequestContext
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
from meristem.harness.program_notes import NotedCall, ProgramNotes
from meristem.host_ports import CallParked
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
#: Whether a call reads, changes, or changes what a person is asked about each time.
CallEffect = Callable[[str, Mapping[str, Any]], str | None]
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
    call_effect: CallEffect | None = None
    more_changes: MoreChanges | None = None
    notes: ProgramNotes = field(default_factory=ProgramNotes)
    #: Who takes the collector of printed text; the worker of this run asks for it.
    printing: ContextVar[Callable[[Any], None] | None] = field(
        default_factory=lambda: ContextVar("printing", default=None)
    )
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
        effect = self._effect(tool_def, args)
        reads = effect == "read"
        if reads:
            self.inside.take(call.tool_name, self.bounds, reads=True)
        else:
            self._not_twice(call.tool_name, args)
        begun = ShownCall.begun(program, call, args)
        if not reads:
            try:
                await self._count_change(
                    program, call.tool_name, single=effect == "single"
                )
            except CallParked as parked:
                # The question for more changes waits: this one was not sent.
                program.ended = parked
                await self.notes.held_back(ctx, tool_def, begun, args)
                raise
        try:
            noted = await self.notes.sent(
                ctx,
                tool_def,
                program=program.call_id,
                number=begun.number,
                arguments=args,
                changes=not reads,
            )
            result = await self._followed(program, begun, noted, ctx, args, handler)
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
        self.notes.begin(ctx, call)
        with self.programs.opened(ctx, call, self.bounds.changes) as program:
            try:
                printing = self.printing.set(
                    partial(self.notes.prints, ctx, call.tool_call_id)
                )
                try:
                    answer = await handler(args)
                finally:
                    self.printing.reset(printing)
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
                self.notes.finish(ctx, call.tool_call_id, text + advice)
                raise _again(fault, text + advice) from None
            if program.ended is not None:
                # The program caught the end of the run as an error; it stays the end.
                raise program.ended
        slim = _slim(answer, self.bounds.printed_chars)
        plain = slim.return_value if isinstance(slim, ToolReturn) else slim
        self.notes.finish(ctx, call.tool_call_id, plain)
        return slim

    async def before_model_request(
        self, ctx: RunContext[Any], request_context: ModelRequestContext
    ) -> ModelRequestContext:
        """After a restart, refuse to go on with another tool of the same name."""
        self.notes.check(_functions(ctx))
        return request_context

    def _not_twice(self, tool: str, args: Mapping[str, Any]) -> None:
        """Answer an equal change of a program that was cut off with what is known."""
        noted = self.notes.repeated(tool, args)
        if noted is None:
            return
        if noted.state == "done":
            said = f"is done already, before the restart. It answered: {noted.result}"
        else:
            said = "was sent before the restart, and its end is not known. Look first."
        raise RuntimeError(
            f"{tool} was not sent again: the same call {said} "
            "Send it once more only when it has to happen a second time."
        )

    async def _count_change(self, program: Program, tool: str, *, single: bool) -> None:
        """Count a change; at the bound the program waits, and the host is asked once.

        The host asks about a ``single`` one in the call itself, every time. So it is not
        one of those that the bound counts, and no answer for more of them covers it.
        """
        if single:
            self.inside.take(tool, self.bounds, reads=False)
            return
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
        begun: ShownCall,
        noted: NotedCall,
        ctx: RunContext[Any],
        args: dict[str, Any],
        handler: WrapToolExecuteHandler,
    ) -> Any:
        tool = begun.tool
        program.called[tool] = None
        await self._tell(begun)
        try:
            result = await handler(args)
        except CallParked as parked:
            await self.notes.ended(ctx, noted, "waits", parked.reference)
            waits = {"waits_for": parked.reference}
            await self._tell(replace(begun, state="waits", result=waits))
            raise
        except Exception as error:
            program.fault = (tool, str(error))
            end = _end_of(error)
            await self.notes.ended(ctx, noted, end, str(error))
            await self._tell(replace(begun, state=end, result=shown(str(error))))
            raise
        plain = result.return_value if isinstance(result, ToolReturn) else result
        program.shapes[tool] = shape_of(to_jsonable_python(plain, fallback=str))
        await self.notes.ended(ctx, noted, ending_of(plain), plain)
        await self._tell(replace(begun, state=ending_of(plain), result=shown(plain)))
        return result

    def _effect(self, tool_def: ToolDefinition, args: Mapping[str, Any]) -> str:
        """``read``, ``change`` or ``single``; what nobody knows is a change."""
        said = None
        if self.call_effect is not None:
            said = self.call_effect(tool_def.name, args)
        if said is None and (tool_def.metadata or {}).get("read_only") is True:
            return "read"
        return said if said in ("read", "single") else "change"

    async def _tell(self, call: ShownCall) -> None:
        if self.show is not None:
            async with self._order:
                await self.show(call)


def _end_of(error: Exception) -> str:
    """A tool that asks for another try did nothing; any other fault may have come late."""
    return "failed" if isinstance(error, ModelRetry | ToolRetryError) else "unclear"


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
    call_effect: CallEffect | None = None,
    more_changes: MoreChanges | None = None,
    waits: Waits = nullcontext,
    notes: ProgramNotes | None = None,
) -> list[AbstractCapability[Any]]:
    """The program tool of one run, with what the run adds to it."""

    calls = ProgramCalls(
        bounds,
        programs,
        inside,
        show,
        call_effect,
        more_changes,
        notes if notes is not None else ProgramNotes(),
    )

    def pool() -> Any:
        return RunWorkers(workers, HELPERS, HELPER_TYPES, waits, calls.printing.get)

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
        calls,
    ]
