"""The time limit of a run counts the time in which the run works (MERISTEM-RUN-R029).

The host can hold a model request until the model has a place, or until a person lets a
paused run go on. It gives such a model as a :class:`PlacedModel`. The run loop takes the
place itself, so only the time until then counts as waiting. A model request or a tool
that is under way is work, however long it takes.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Callable, Generator
from contextlib import (
    AbstractAsyncContextManager,
    AsyncExitStack,
    asynccontextmanager,
    contextmanager,
    nullcontext,
)
from typing import Any

from pydantic_ai import RunContext
from pydantic_ai.capabilities import AbstractCapability, WrapToolExecuteHandler
from pydantic_ai.messages import ModelResponse, ToolCallPart
from pydantic_ai.models.wrapper import WrapperModel
from pydantic_ai.tools import ToolDefinition

__all__ = ["ClockedModel", "ClockedTools", "PlacedModel", "RunClock", "place_of"]

#: Gives one place for one request; to enter it can take long.
Place = Callable[[], AbstractAsyncContextManager[Any]]


class RunClock:
    """How long one run only waited, and its limit, which moves by that time."""

    def __init__(self, shared: RunClock | None = None) -> None:
        """``shared`` is the clock of a budget that several runs have together."""
        self._shared = shared
        self._working = self._waiting = 0
        self._stopped_at: float | None = None
        self._held_s = 0.0
        self._limits: list[asyncio.Timeout] = []
        self._paused: list[tuple[asyncio.Timeout, float]] = []

    @property
    def held_s(self) -> float:
        """The seconds until now in which something waited and nothing worked."""
        return self._held_s + self._since_stop()

    def _since_stop(self) -> float:
        return 0.0 if self._stopped_at is None else _now() - self._stopped_at

    @contextmanager
    def working(self) -> Generator[None]:
        """The run works in this block."""
        self._change(working=1)
        try:
            yield
        finally:
            self._change(working=-1)

    @contextmanager
    def waiting(self) -> Generator[None]:
        """This part of the run only waits in this block."""
        self._change(waiting=1)
        try:
            yield
        finally:
            self._change(waiting=-1)

    @asynccontextmanager
    async def limited(self, limit: asyncio.Timeout) -> AsyncGenerator[asyncio.Timeout]:
        """Run the block under ``limit``, which stands still while the run only waits."""
        async with limit:
            self._limits.append(limit)
            try:
                yield limit
            finally:
                self._limits.remove(limit)

    def _change(self, *, working: int = 0, waiting: int = 0) -> None:
        self._working += working
        self._waiting += waiting
        held = self._waiting > 0 and not self._working
        if held != (self._stopped_at is not None):
            self._turn(held)
        if self._shared is not None:
            self._shared._change(working=working, waiting=waiting)

    def _turn(self, held: bool) -> None:
        if held:
            self._stopped_at = _now()
            self._paused = [_paused(limit) for limit in self._limits if _live(limit)]
            return
        gone = self._since_stop()
        self._held_s, self._stopped_at = self._held_s + gone, None
        for limit, when in self._paused:
            limit.reschedule(when + gone)
        self._paused = []


def _now() -> float:
    return asyncio.get_running_loop().time()


def _live(limit: asyncio.Timeout) -> bool:
    return limit.when() is not None and not limit.expired()


def _paused(limit: asyncio.Timeout) -> tuple[asyncio.Timeout, float]:
    """Take the limit off, and keep where it was."""
    when = limit.when()
    assert when is not None
    limit.reschedule(None)
    return limit, when


class PlacedModel(WrapperModel):
    """A model of the host with a limited number of places; each request takes one."""

    def __init__(self, wrapped: Any, place: Place) -> None:
        super().__init__(wrapped)
        self.place = place

    async def request(self, *args: Any, **kwargs: Any) -> ModelResponse:
        async with self.place():
            return await super().request(*args, **kwargs)

    @asynccontextmanager
    async def request_stream(self, *args: Any, **kwargs: Any) -> AsyncGenerator[Any]:
        async with self.place():
            async with super().request_stream(*args, **kwargs) as stream:
                yield stream


def place_of(model: Any) -> tuple[Any, Place | None]:
    """The model without its places, and what gives them; the run takes them itself."""
    return (
        (model.wrapped, model.place)
        if isinstance(model, PlacedModel)
        else (model, None)
    )


class ClockedModel(WrapperModel):
    """The model of a run: a request waits for its place, and then it is work."""

    def __init__(self, wrapped: Any, clock: RunClock, place: Place | None) -> None:
        super().__init__(wrapped)
        self._clock, self._place = clock, place or nullcontext

    @asynccontextmanager
    async def _placed(self) -> AsyncGenerator[None]:
        async with AsyncExitStack() as held:
            with self._clock.waiting():
                await held.enter_async_context(self._place())
            with self._clock.working():
                yield

    async def request(self, *args: Any, **kwargs: Any) -> ModelResponse:
        async with self._placed():
            return await super().request(*args, **kwargs)

    @asynccontextmanager
    async def request_stream(self, *args: Any, **kwargs: Any) -> AsyncGenerator[Any]:
        async with self._placed():
            async with super().request_stream(*args, **kwargs) as stream:
                yield stream


class ClockedTools(AbstractCapability[Any]):
    """Each tool of an agent that is under way is work of its run."""

    def __init__(self, clock: RunClock) -> None:
        self._clock = clock

    async def wrap_tool_execute(
        self,
        ctx: RunContext[Any],
        *,
        call: ToolCallPart,
        tool_def: ToolDefinition,
        args: dict[str, Any],
        handler: WrapToolExecuteHandler,
    ) -> Any:
        with self._clock.working():
            return await handler(args)
