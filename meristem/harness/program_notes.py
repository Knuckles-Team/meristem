"""What the programs of a run called, kept until they ended (MERISTEM-RUN-R037.3).

The state of a program is lost with its worker. So the run notes each call inside before
it is sent and its result after it, and saves around each change. A run that is restored
gives the model this list in the place of the program, and no program runs again.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from typing import Any

from pydantic_ai import RunContext
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    ToolCallPart,
    ToolReturnPart,
)
from pydantic_ai.tools import ToolDefinition
from pydantic_core import to_jsonable_python

from meristem.harness.program_bounds import PROGRAM_TOOL
from meristem.harness.program_calls import ShownCall
from meristem.host_ports import CallParked, CutOffCall, CutOffCalls

__all__ = [
    "NotedCall",
    "ProgramNotes",
    "StepNotes",
    "ToolChanged",
    "digest_of_tool",
    "step_of",
]

#: How much of one result, and of all results of a step, the notes hold.
_RESULT_CHARS = 4_000
_ALL_CHARS = 120_000
_PRINTED_CHARS = 8_000
_STATES = frozenset(
    {"running", "done", "failed", "refused", "waits", "unclear", "unsent"}
)


class ToolChanged(RuntimeError):
    """A tool that a program called before the restart is another one now."""

    code = "CHECKPOINT_UNAVAILABLE"

    def __init__(self, tool: str) -> None:
        super().__init__(
            f"{self.code}: the tool {tool} changed or went away since the run stopped"
        )


def digest_of_tool(tool: ToolDefinition) -> str:
    """The digest of what the model was told about ``tool``."""
    told = {
        "name": tool.name,
        "description": tool.description,
        "takes": tool.parameters_json_schema,
    }
    return hashlib.sha256(_text(told).encode()).hexdigest()


def _text(value: Any) -> str:
    plain = to_jsonable_python(value, fallback=str)
    return json.dumps(plain, sort_keys=True, ensure_ascii=False)


def step_of(ctx: RunContext[Any]) -> str:
    """The step of the plan that ``ctx`` works at, by the name of the checkpoint."""
    deps = ctx.deps
    task = getattr(deps, "task_id", None)
    return task or f"step:{getattr(getattr(deps, 'state', None), 'step', 1) - 1}"


@dataclass(slots=True)
class NotedCall:
    """One call inside of a program."""

    program: str
    number: int
    tool: str
    #: The arguments as sorted JSON, so that equal calls are equal texts.
    arguments: str
    changes: bool
    tool_digest: str
    state: str = "running"
    #: The result as JSON, or the text of a refusal; ``None`` when it was not kept.
    result: str | None = None

    def __post_init__(self) -> None:
        if self.state not in _STATES:
            raise ValueError("the state of a noted call is unknown")

    @property
    def call_id(self) -> str:
        return f"{self.program}__{self.number}"

    def end(self, state: str, result: Any) -> None:
        """Note how the call ended."""
        self.state = state
        text = result if isinstance(result, str) else _text(result)
        if len(text) > _RESULT_CHARS:
            text = f"{text[:_RESULT_CHARS]} [of {len(text)} characters]"
        self.result = text

    @property
    def told(self) -> dict[str, Any]:
        """The call as the model reads it."""
        kept = {} if self.result is None else {"result": self.result}
        return {"tool": self.tool, "arguments": json.loads(self.arguments), **kept}


@dataclass(slots=True)
class StepNotes:
    """The programs of the last answer of the model in one step."""

    messages: list[ModelMessage] = field(default_factory=list)
    calls: list[NotedCall] = field(default_factory=list)
    printed: dict[str, str] = field(default_factory=dict)
    #: The collector of the program that runs now; it grows until the program ends.
    prints: tuple[str, Any] | None = None
    #: The programs that ended, with what the model would have read.
    ended: dict[str, str] = field(default_factory=dict)

    def read_printed(self) -> dict[str, str]:
        """What each program printed until now, within its bound."""
        if self.prints is not None:
            program, collector = self.prints
            if text := str(getattr(collector, "output", "")):
                self.printed[program] = text[-_PRINTED_CHARS:]
        return self.printed

    @property
    def kept(self) -> bool:
        """Whether a change was sent or a call waits, so that the step can not begin anew."""
        return any(call.changes or call.state == "waits" for call in self.calls)

    def _answer(self, program: str) -> dict[str, Any]:
        mine = [call for call in self.calls if call.program == program]

        def those(*states: str) -> list[dict[str, Any]]:
            return [call.told for call in mine if call.state in states]

        parts = {
            "done": those("done"),
            "unclear": those("unclear", "running"),
            "refused_or_failed": those("refused", "failed"),
            "not_sent": those("unsent", "waits"),
            "printed": self.printed.get(program, ""),
        }
        return {
            "cut_off": True,
            **{name: part for name, part in parts.items() if part},
            "what_to_do": (
                "This program was cut off and does not run again. Its variables are "
                "gone. What is done stays done: do not send it again. A call that is "
                "unclear may have been carried out: look before you repeat it. Write a "
                "new program for the rest."
            ),
        }

    def answers(self) -> ModelRequest:
        """What the model reads in the place of the answers that never came."""
        last = self.messages[-1]
        assert isinstance(last, ModelResponse)
        parts = []
        for call in last.tool_calls:
            if call.tool_name != PROGRAM_TOOL:
                content: Any = "Not carried out: the run was cut off. Ask again."
            elif call.tool_call_id in self.ended:
                content = self.ended[call.tool_call_id]
            elif any(noted.program == call.tool_call_id for noted in self.calls):
                content = self._answer(call.tool_call_id)
            else:
                content = "This program was not begun: the run was cut off."
            parts.append(ToolReturnPart(call.tool_name, content, call.tool_call_id))
        return ModelRequest(parts=parts)


Save = Callable[[], Awaitable[None]]


@dataclass
class ProgramNotes:
    """The notes of one run. Without ``save`` nothing outlives the process."""

    save: Save | None = None
    steps: dict[str, StepNotes] = field(default_factory=dict)
    #: Changes of programs that were cut off. An equal one is answered with them once.
    earlier: list[NotedCall] = field(default_factory=list)
    #: The digests of the tools behind ``earlier`` still have to be compared.
    unchecked: bool = False
    #: A call waits for a person, and the run ends its work for it.
    parked: bool = False

    def begin(self, ctx: RunContext[Any], call: ToolCallPart) -> None:
        """Note the talk up to the program ``call``."""
        step, talk = step_of(ctx), list(ctx.messages)
        here = self.steps.get(step)
        if here is None or not here.messages or here.messages[-1] is not talk[-1]:
            self.steps[step] = StepNotes(talk)

    def prints(self, ctx: RunContext[Any], program: str, collector: Any) -> None:
        """Take the collector of what ``program`` prints from now on."""
        self.steps[step_of(ctx)].prints = (program, collector)

    async def sent(
        self,
        ctx: RunContext[Any],
        tool: ToolDefinition,
        *,
        program: str,
        number: int,
        arguments: Mapping[str, Any],
        changes: bool,
    ) -> NotedCall:
        """Note a call before it is sent; a change is saved first."""
        noted = NotedCall(
            program, number, tool.name, _text(arguments), changes, digest_of_tool(tool)
        )
        self.steps[step_of(ctx)].calls.append(noted)
        await self._kept(noted)
        return noted

    async def held_back(
        self,
        ctx: RunContext[Any],
        tool: ToolDefinition,
        call: ShownCall,
        arguments: Mapping[str, Any],
    ) -> None:
        """Note a change that was not sent, as the run ends its work before it."""
        noted = NotedCall(
            call.program,
            call.number,
            tool.name,
            _text(arguments),
            True,
            digest_of_tool(tool),
            "unsent",
        )
        self.steps[step_of(ctx)].calls.append(noted)
        self.parked = True
        await self._kept(noted)

    async def ended(
        self, ctx: RunContext[Any], noted: NotedCall, state: str, result: Any
    ) -> None:
        """Note how a call ended; that of a change is saved at once."""
        noted.end(state, result)
        self.parked = self.parked or state == "waits"
        calls = self.steps[step_of(ctx)].calls
        if sum(len(call.result or "") for call in calls) > _ALL_CHARS:
            # What only reads can be read again.
            oldest = next(
                (call for call in calls if call.result and not call.changes), noted
            )
            oldest.result = None
        await self._kept(noted, state == "waits")

    async def _kept(self, noted: NotedCall, waits: bool = False) -> None:
        if (noted.changes or waits) and self.save is not None:
            await self.save()

    def finish(self, ctx: RunContext[Any], program: str, answer: Any) -> None:
        """Note that ``program`` ended and what the model reads of it."""
        text = answer if isinstance(answer, str) else _text(answer)
        self.steps[step_of(ctx)].ended[program] = text[: 2 * _RESULT_CHARS]

    def repeated(self, tool: str, arguments: Mapping[str, Any]) -> NotedCall | None:
        """The change before the restart that this one repeats; answered once."""
        text = _text(arguments)
        for noted in self.earlier:
            if (noted.tool, noted.arguments) == (tool, text):
                self.earlier.remove(noted)
                return noted
        return None

    def check(self, tools: Mapping[str, ToolDefinition]) -> None:
        """Refuse to go on with a tool that is not the one of before.

        Raises:
            ToolChanged: a tool of a noted change is gone, or the model is told
                something else about it now.
        """
        for noted in self.earlier if self.unchecked else ():
            now = tools.get(noted.tool)
            if now is None or digest_of_tool(now) != noted.tool_digest:
                raise ToolChanged(noted.tool)
        self.unchecked = False

    async def go_on(self, step: str, run_id: str, ask: CutOffCalls | None) -> list[Any]:
        """The talk of ``step`` with an answer for each program that was cut off.

        The host knows what became of a call, and sends one that waited for a person
        when the yes is there. It is asked for each such call once, in order.
        """
        here = self.steps[step]
        for noted in here.calls:
            if noted.state not in ("running", "waits"):
                continue
            if ask is None:
                noted.state = "unsent" if noted.state == "waits" else "unclear"
                noted.state = noted.state if noted.changes else "unsent"
                continue
            waited = noted.state == "waits"
            # From here on nobody may take it for one that was not sent.
            noted.state = "running"
            await self._kept(noted, waited)
            end = await ask(
                CutOffCall(
                    run_id,
                    noted.call_id,
                    noted.tool,
                    json.loads(noted.arguments),
                    waited=waited,
                )
            )
            if end.state == "waits":
                noted.state = "waits"
                await self._kept(noted, True)
                raise CallParked(end.reference)
            noted.end(end.state, end.result)
            await self._kept(noted, waited)
        self.earlier += [
            call
            for call in here.calls
            if call.changes and call.state in ("done", "unclear")
        ]
        self.unchecked = True
        talk = [*here.messages, here.answers()]
        del self.steps[step]
        return talk

    def fields(self, dump: Callable[[Sequence[Any]], Any]) -> dict[str, Any]:
        """The notes as plain data for the checkpoint."""
        steps = {
            step: {
                "messages": dump(notes.messages),
                "calls": [asdict(call) for call in notes.calls],
                "printed": notes.read_printed(),
                "ended": notes.ended,
            }
            for step, notes in self.steps.items()
            if notes.kept
        }
        return {"steps": steps, "earlier": [asdict(call) for call in self.earlier]}

    @staticmethod
    def calls_of(stored: Iterable[Mapping[str, Any]]) -> list[NotedCall]:
        """The calls that :meth:`fields` wrote; a wrong field raises."""
        return [NotedCall(**call) for call in stored]
