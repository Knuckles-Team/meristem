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

__all__ = ["OpenPrograms", "Program", "ShownCall", "ending_of", "shape_of", "shown"]

#: How much of a result an event of a call shows; the program has it whole.
_SHOWN_CHARS = 2_000


@dataclass(slots=True)
class Program:
    """What the run knows of one program that is under way."""

    call_id: str
    #: Changes that it sent, and how many it may send without a new question.
    changes: int = 0
    allowed: int = 0
    shapes: dict[str, Any] = field(default_factory=dict)
    #: The names of the tools it called, in the order of their first call.
    called: dict[str, None] = field(default_factory=dict)
    #: The last call inside that raised, and what it said.
    fault: tuple[str, str] | None = None
    #: The end of the run that a call inside met; the program can not go around it.
    ended: Exception | None = None
    asking: asyncio.Lock = field(default_factory=asyncio.Lock)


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

    def around(self, ctx: RunContext[Any], call: ToolCallPart) -> Program | None:
        """The program that ``call`` stands in; ``None`` for a call of the model."""
        program, _, number = call.tool_call_id.rpartition("__")
        return self._open.get((ctx.run_id, program)) if number.isdigit() else None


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
