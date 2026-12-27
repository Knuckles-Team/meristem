"""The calls inside of the programs of a run (MERISTEM-RUN-R037.2).

A call inside of a program is a call of the run: the same checks, bounds and records hold.
Its id names the call of its program and its number there.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

from pydantic_ai import RunContext
from pydantic_ai.messages import ToolCallPart
from pydantic_core import to_jsonable_python

from meristem.harness.program_bounds import ProgramBounds

__all__ = [
    "INSIDE",
    "CallsSpent",
    "InsideCount",
    "OpenPrograms",
    "Program",
    "ShownCall",
    "ending_of",
    "rows_of",
    "shape_of",
    "shown",
]

#: The mark in the metadata of a call's context: the call of the program around it.
INSIDE = "inside_program"

#: How much of a result an event of a call shows; the program has it whole.
_SHOWN_CHARS = 2_000


@dataclass(slots=True)
class Program:
    """What the run knows of one program that is under way."""

    call_id: str
    #: Changes that it sent, and how many it may send without a new question.
    changes: int = 0
    allowed: int = 0
    #: Calls that the framework counted beside the program itself.
    counted: int = 0
    shapes: dict[str, Any] = field(default_factory=dict)
    #: The names of the tools it called, in the order of their first call.
    called: dict[str, None] = field(default_factory=dict)
    #: The last call inside that raised, and what it said.
    fault: tuple[str, str] | None = None
    #: The end of the run that a call inside met; the program can not go around it.
    ended: Exception | None = None
    asking: asyncio.Lock = field(default_factory=asyncio.Lock)


class CallsSpent(RuntimeError):
    """The run used up its calls inside of programs; the run itself goes on."""

    code = "PROGRAM_CALLS_SPENT"


@dataclass(slots=True)
class InsideCount:
    """The calls inside of the programs of a run, and of everything that it started."""

    reads: int = 0
    changes: int = 0
    #: The count of a tree of runs; its bounds hold for all of them together.
    tree: InsideCount | None = None

    def take(self, tool: str, bounds: ProgramBounds, *, reads: bool) -> None:
        """Count a call before it is sent, or refuse it by name."""
        kind = "reads" if reads else "changes"
        most = bounds.run_reads if reads else bounds.run_changes
        used = getattr(self.tree or self, kind)
        if used >= most:
            raise CallsSpent(
                f"{CallsSpent.code}: {tool} was not sent. This run may send {most} calls "
                f"in programs that are {kind}, and it sent {used}. No later program can "
                "send one either. What was answered before stays: finish with it."
            )
        self.add(**{kind: 1})

    def add(self, *, reads: int = 0, changes: int = 0) -> None:
        """Count calls that were sent, also those of a run that this one started."""
        self.reads += reads
        self.changes += changes
        if self.tree is not None:
            self.tree.add(reads=reads, changes=changes)

    @property
    def fields(self) -> dict[str, int]:
        """The counts for a record."""
        return {"program_reads": self.reads, "program_changes": self.changes}


class OpenPrograms:
    """The programs of one run that are under way."""

    def __init__(self) -> None:
        self._open: dict[tuple[str | None, str], Program] = {}
        self._called: dict[str, dict[str, None]] = {}
        #: For a program that ended with a fault: the tool and what the tool said.
        self.faults: dict[str, tuple[str, str]] = {}
        #: The agent runs whose worker is full, so their next program begins anew.
        self.full: set[str | None] = set()

    @contextmanager
    def opened(
        self, ctx: RunContext[Any], call: ToolCallPart, allowed: int
    ) -> Iterator[Program]:
        """The program of ``call``, as long as it runs."""
        key = (ctx.run_id, call.tool_call_id)
        program = self._open[key] = Program(call.tool_call_id, allowed=allowed)
        self._called[call.tool_call_id] = program.called
        try:
            yield program
        finally:
            del self._open[key]

    def named(self, tool: str, call_id: str) -> str:
        """``tool``, or the tools that this program called: they say more to a person."""
        return ", ".join(self._called.get(call_id, ())) or tool

    def around(self, ctx: RunContext[Any]) -> Program | None:
        """The program around the present call; ``None`` for a call of the model."""
        program = (ctx.metadata or {}).get(INSIDE)
        return None if program is None else self._open.get((ctx.run_id, program))


def _number(call_id: str) -> int:
    tail = call_id.rpartition("__")[2]
    return int(tail) if tail.isdigit() else 0


def _kind(value: Any) -> str:
    return "null" if value is None else type(value).__name__


#: A name of a field; anything else that is a key is data, like an address or an id.
_FIELD = re.compile(r"[A-Za-z_][A-Za-z_\-]{0,39}")
_MOST_FIELDS = 30


def shape_of(value: Any, depth: int = 4) -> Any:
    """The names and kinds in ``value``, and never a value or a key that is data."""
    if isinstance(value, Mapping):
        named = all(isinstance(key, str) and _FIELD.fullmatch(key) for key in value)
        if not value or depth <= 0:
            return "object"
        if named and len(value) <= _MOST_FIELDS:
            return {key: shape_of(part, depth - 1) for key, part in value.items()}
        return {"<key>": shape_of(next(iter(value.values())), depth - 1)}
    if isinstance(value, list | tuple):
        return [shape_of(value[0], depth - 1)] if value and depth > 0 else "list"
    return _kind(value)


def _inner(level: list[Any]) -> list[Any]:
    """What stands one level deeper; the words of a tool server beside its data are none."""
    found: list[Any] = []
    for one in level:
        if isinstance(one, Mapping):
            data = one.get("structuredContent")
            found += one.values() if data is None else [data]
    return found


def rows_of(value: Any, depth: int = 5) -> int | None:
    """How many rows an answer brought: the longest list that stands nearest to its top."""
    level = [value]
    for _ in range(depth):
        lists = [len(one) for one in level if isinstance(one, list | tuple)]
        if lists or not level:
            return max(lists, default=None)
        level = _inner(level)
    return None


@dataclass(frozen=True, slots=True)
class ShownCall:
    """What the record of a run says about one call inside of a program."""

    program: str
    number: int
    call_id: str
    tool: str
    state: str
    args: Any = None
    result: Any = None
    #: How many rows the whole result has; ``None`` when it is no list.
    rows: int | None = None

    @classmethod
    def begun(cls, program: Program, call: ToolCallPart, args: Any) -> ShownCall:
        """The record of a call that is sent now."""
        number = _number(call.tool_call_id)
        return cls(
            program.call_id,
            number,
            call.tool_call_id,
            call.tool_name,
            "running",
            shown(args),
        )

    @property
    def fields(self) -> dict[str, Any]:
        """The same fields as those of a call of the model, with its place."""
        ended = self.state != "running"
        said = {"result": self.result, "retry": False} if ended else {}
        if self.rows is not None:
            said["rows"] = self.rows
        return {
            "tool_call_id": self.call_id,
            "name": self.tool,
            **({} if ended else {"arguments": self.args, "args_valid": True}),
            **said,
            "parent_tool_call_id": self.program,
            "seq": self.number,
            "state": self.state,
        }


def shown(value: Any) -> Any:
    plain = to_jsonable_python(value, fallback=str)
    text = str(plain)
    if len(text) <= _SHOWN_CHARS:
        return plain
    return {
        "whole": False,
        "characters": len(text),
        "begins": text[: _SHOWN_CHARS // 2],
        "kept": "not kept",
    }


def ending_of(result: Any) -> str:
    """``refused`` for an answer that says so itself, else ``done``."""
    refused = isinstance(result, Mapping) and result.get("ok") is False
    return "refused" if refused else "done"
