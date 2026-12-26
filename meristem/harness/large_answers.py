"""An answer of a tool that is too large for the model is kept and read in pages.

(MERISTEM-RUN-R033.) A tool can answer with more text than the context of a model holds.
The run then keeps the whole answer. The model gets its size, its shape and a first page,
and reads on with ``read_answer``: by place, by position or by words. When all answers
together grow too large, the oldest ones are set aside in the same way.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Annotated, Any

from pydantic import Field
from pydantic_ai import RunContext
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.messages import (
    BinaryContent,
    ModelMessage,
    ModelRequest,
    ToolCallPart,
    ToolReturn,
    ToolReturnPart,
)
from pydantic_ai.models import ModelRequestContext
from pydantic_ai.tools import ToolDefinition
from pydantic_ai.toolsets import FunctionToolset
from pydantic_core import to_jsonable_python

from meristem.harness.program_calls import OpenPrograms
from meristem.harness.refused_calls import refusal_of

__all__ = ["READ_TOOL", "KeptAnswers", "LargeAnswers"]

READ_TOOL = "read_answer"
#: A smaller answer is never set aside, because the note about it is as long.
_WORTH = 1_000
_SHAPE_LINES = 40
_AROUND = 300
_STEP = re.compile(r'\[(\d+)\]|\["([^"]*)"\]|([^.\[\]]+)')
_PLAIN = re.compile(r"[^.\[\]\"]+")

_Answer = Annotated[str, Field(description="The name of the kept answer.")]
_Path = Annotated[
    str,
    Field(
        description="The place in the answer, as its shape names it, for example "
        "result.items[3]. Empty means the largest list or text."
    ),
]
_Start = Annotated[
    int, Field(ge=0, description="The item or character to begin at: next_start.")
]
_Find = Annotated[
    str,
    Field(description="Give only items or passages that hold all of these words."),
]


def _text(value: Any) -> str:
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def _unfold(value: Any) -> Any:
    """``value`` with each text that is itself a JSON object or list read as such."""
    if isinstance(value, Mapping):
        return {str(key): _unfold(part) for key, part in value.items()}
    if isinstance(value, list | tuple):
        return [_unfold(part) for part in value]
    if isinstance(value, str) and value.lstrip()[:1] in ("{", "["):
        try:
            return _unfold(json.loads(value))
        except (ValueError, RecursionError):
            return value
    return value


def _holds_media(result: Any) -> bool:
    parts = result if isinstance(result, list | tuple) else (result,)
    return any(isinstance(part, BinaryContent | ToolReturn) for part in parts)


def _children(value: Any, path: str) -> Iterator[tuple[str, Any]]:
    if isinstance(value, Mapping):
        for key, part in value.items():
            plain = _PLAIN.fullmatch(key) is not None
            yield f"{path}.{key}".lstrip(".") if plain else f'{path}["{key}"]', part
    elif isinstance(value, list):
        for number, part in enumerate(value):
            yield f"{path}[{number}]", part


def _largest(value: Any, path: str = "") -> str:
    """The place of the list or text that makes up most of an answer."""
    if not isinstance(value, Mapping) or not value:
        return path
    place, part = max(_children(value, path), key=lambda each: len(_text(each[1])))
    return _largest(part, place)


def _said(value: Any) -> str:
    """One line about a part of an answer."""
    if isinstance(value, Mapping):
        return "object with " + ", ".join(list(value)[:20])
    if isinstance(value, list):
        inner = f", the first an {_said(value[0])}" if value else ""
        return f"list of {len(value)}{inner}"
    return f"text of {len(value)} characters" if isinstance(value, str) else "value"


def _shape(value: Any) -> list[str]:
    """The larger parts of an answer, each with its place, from the outside in."""
    lines: list[str] = []
    level = [("", value)]
    while level and len(lines) < _SHAPE_LINES:
        parts = [each for place, part in level for each in _children(part, place)]
        lines += [
            f"{place}: {_said(part)}" for place, part in parts if len(_text(part)) > 200
        ]
        level = [each for each in parts if isinstance(each[1], Mapping)]
    return [line[:300] for line in lines[:_SHAPE_LINES]]


class _NoSuchPlace(LookupError):
    """The path names no part of the answer; it holds the last place that exists."""


def _at(value: Any, path: str) -> Any:
    for index, quoted, name in _STEP.findall(path):
        try:
            value = value[int(index)] if index else value[quoted or name]
        except (LookupError, TypeError):
            raise _NoSuchPlace(_said(value)) from None
    return value


def _matches(text: str, words: Sequence[str]) -> bool:
    folded = text.casefold()
    return all(word in folded for word in words)


def _passages(text: str, words: Sequence[str], start: int) -> Iterator[tuple[int, str]]:
    """Pieces of a text that hold all words, each with the place after it."""
    folded, first = text.casefold(), words[0]
    at = folded.find(first, start)
    while at >= 0:
        end = at + _AROUND
        piece = text[max(0, at - _AROUND) : end]
        if _matches(piece, words):
            yield end, piece
        at = folded.find(first, end)


def _items(
    items: list[Any], words: Sequence[str], start: int
) -> Iterator[tuple[int, Any]]:
    """The items from ``start`` on that hold all words, each with the place after it."""
    for number, item in enumerate(items[start:], start):
        if _matches(_text(item), words):
            yield number + 1, {"index": number, "item": item}


def _filled(
    found: Iterator[tuple[int, Any]], room: int
) -> tuple[list[Any], int | None]:
    """As many pieces as fit, and where the next page begins."""
    page: list[Any] = []
    after = 0
    for end, piece in found:
        room -= len(_text(piece))
        if room < 0 and page:
            return page, after
        page.append(piece if room >= 0 else _too_large(piece))
        after = end
    return page, None


def _too_large(piece: Any) -> Any:
    """What stands for one item that alone is larger than a page."""
    if not isinstance(piece, dict):
        return piece
    return {"index": piece["index"], "too_large": _shape(piece["item"])}


@dataclass(slots=True)
class KeptAnswers:
    """The whole answers of one run, by name."""

    page_chars: int
    held: dict[str, Any] = field(default_factory=dict)

    def keep(self, value: Any) -> str:
        """Keep an answer; its name."""
        name = f"answer-{len(self.held) + 1}"
        self.held[name] = _unfold(value)
        return name

    def first(self, value: Any, size: int) -> dict[str, Any]:
        """What the model reads in the place of an answer that is too large."""
        name = self.keep(value)
        held = self.held[name]
        page = self.read(name, room=self.page_chars // 2)
        return {
            "kept_as": name,
            "whole": False,
            "characters": size,
            "shape": _shape(held),
            "first_page": page,
            "next": "This is not the whole answer. The variables of your program are "
            f"still there: choose what you need. Or await {READ_TOOL}(answer='{name}', "
            "find='words') in a program.",
        }

    def read(
        self, name: str, path: str = "", start: int = 0, find: str = "", room: int = 0
    ) -> dict[str, Any]:
        """One page of a kept answer."""
        if name not in self.held:
            return {"status": "no_such_answer", "kept": list(self.held)}
        held = self.held[name]
        place = path or _largest(held)
        try:
            part = _at(held, place)
        except _NoSuchPlace as last:
            return {"status": "no_such_place", "shape": _shape(held), "last": str(last)}
        words = find.casefold().split()
        return {"path": place, **self._page(part, words, start, room or self._room)}

    @property
    def _room(self) -> int:
        """A page leaves some room for what stands around it."""
        return self.page_chars * 9 // 10

    def _page(
        self, part: Any, words: list[str], start: int, room: int
    ) -> dict[str, Any]:
        if isinstance(part, list):
            items, after = _filled(_items(part, words, start), room)
            return {"of": len(part), "items": items, "next_start": after}
        if isinstance(part, Mapping) and len(_text(part)) > room:
            return {"status": "name_a_part", "shape": _shape(part)}
        if not isinstance(part, str):
            return {"value": part}
        if words:
            passages, after = _filled(_passages(part, words, start), room)
            return {"of": len(part), "passages": passages, "next_start": after}
        end = start + room
        after = end if end < len(part) else None
        return {"of": len(part), "text": part[start:end], "next_start": after}


class LargeAnswers(AbstractCapability[Any]):
    """Keeps what the tools of a run answer within the context of its model."""

    def __init__(
        self,
        answer_chars: int,
        history_chars: int,
        *,
        kept: KeptAnswers | None = None,
        programs: OpenPrograms | None = None,
    ) -> None:
        self._programs = OpenPrograms() if programs is None else programs
        self.kept = kept if kept is not None else KeptAnswers(answer_chars)
        self._answer, self._history = answer_chars, history_chars
        self._aside: dict[str, str] = {}

    async def for_run(self, ctx: RunContext[Any]) -> LargeAnswers:
        """Each agent run sets its own answers aside; the run keeps them all."""
        return LargeAnswers(
            self._answer, self._history, kept=self.kept, programs=self._programs
        )

    def get_toolset(self) -> FunctionToolset[Any]:
        toolset: FunctionToolset[Any] = FunctionToolset()
        toolset.add_function(self.read_answer, metadata={"read_only": True})
        return toolset

    async def read_answer(
        self, answer: _Answer, path: _Path = "", start: _Start = 0, find: _Find = ""
    ) -> dict[str, Any]:
        """Read more of an answer that was too large to be given whole.

        It reads what this run already got and calls no other tool again.
        """
        return self.kept.read(answer, path, start, find)

    async def prepare_tools(
        self, ctx: RunContext[Any], tool_defs: list[ToolDefinition]
    ) -> list[ToolDefinition]:
        """Offer the reading tool once there is something to read."""
        if self.kept.held:
            return tool_defs
        return [tool for tool in tool_defs if tool.name != READ_TOOL]

    async def after_tool_execute(
        self,
        ctx: RunContext[Any],
        *,
        call: ToolCallPart,
        tool_def: ToolDefinition,
        args: dict[str, Any],
        result: Any,
    ) -> Any:
        """Give the model a first page in the place of an answer that is too large."""
        if self._programs.around(ctx, call) is not None:
            # A program gets each answer whole; only its last line reaches the model.
            return result
        if isinstance(result, ToolReturn) and not _holds_media(result.return_value):
            return replace(result, return_value=self._fitting(result.return_value))
        return result if _holds_media(result) else self._fitting(result)

    def _fitting(self, result: Any) -> Any:
        plain = to_jsonable_python(result, fallback=str)
        size = len(_text(plain))
        return result if size <= self._answer else self.kept.first(plain, size)

    async def before_model_request(
        self, ctx: RunContext[Any], request_context: ModelRequestContext
    ) -> ModelRequestContext:
        """Set the oldest answers aside when all together are too large."""
        messages = list(request_context.messages)
        self._set_aside(messages)
        if not self._aside:
            return request_context
        return replace(request_context, messages=list(map(self._shown, messages)))

    def _set_aside(self, messages: list[ModelMessage]) -> None:
        """Choose answers, the oldest first and never one of the last message."""
        sizes = {
            part.tool_call_id: (len(_text(part.model_response_str())), part, message)
            for message in messages
            if isinstance(message, ModelRequest)
            for part in message.parts
            if isinstance(part, ToolReturnPart) and part.tool_call_id not in self._aside
        }
        total = sum(size for size, _, _ in sizes.values())
        if total <= self._history:
            return
        for call_id, (size, part, message) in sizes.items():
            # Down to half, so that not each request sets something aside.
            if total <= self._history // 2 or message is messages[-1]:
                return
            if size > _WORTH and refusal_of(part) is None:
                self._aside[call_id] = self.kept.keep(
                    to_jsonable_python(part.content, fallback=str)
                )
                total -= size

    def _shown(self, message: ModelMessage) -> ModelMessage:
        if not isinstance(message, ModelRequest):
            return message
        return replace(message, parts=[self._note(part) for part in message.parts])

    def _note(self, part: Any) -> Any:
        """A short note in the place of an answer that was set aside."""
        name = self._aside.get(getattr(part, "tool_call_id", None) or "")
        if name is None or not isinstance(part, ToolReturnPart):
            return part
        note = {
            "kept_as": name,
            "whole": False,
            "next": "This older answer was set aside to save room. In a program, "
            f"await {READ_TOOL}(answer='{name}') gives it again.",
        }
        return replace(part, content=note)
