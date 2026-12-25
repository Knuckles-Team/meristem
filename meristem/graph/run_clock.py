"""The time limit of a run counts the time in which the run works (MERISTEM-RUN-R029).

The host can hold a model request until the model has a place, or until a person lets a
paused run go on. It gives such a model as a :class:`PlacedModel`. The run loop takes the
place itself, so only the time until then counts as waiting. A model request or a tool
that is under way is work, however long it takes. So is everything else that the run does
beside a task that waits.

A tool can start another run. The host gives that run the :class:`ToolWork` of the tool as
``RunRequest.outer``. While every run that the tool started only waits, the tool waits too.
"""

from __future__ import annotations

import asyncio
import math
from collections import Counter
from collections.abc import AsyncGenerator, Callable, Generator, Hashable
from contextlib import (
    AbstractAsyncContextManager,
    AbstractContextManager,
    AsyncExitStack,
    asynccontextmanager,
    contextmanager,
    nullcontext,
)
from dataclasses import dataclass
from enum import Enum
from typing import Any, Protocol

from pydantic_ai import RunContext
from pydantic_ai.capabilities import AbstractCapability, WrapToolExecuteHandler
from pydantic_ai.messages import ModelResponse, ToolCallPart
from pydantic_ai.models.wrapper import WrapperModel
from pydantic_ai.tools import ToolDefinition

__all__ = [
    "ClockedModel",
    "DEFAULT_MAX_HELD_SECONDS",
    "ClockedTools",
    "PlacedModel",
    "RunClock",
    "ToolScope",
    "ToolWork",
    "WAITED_TOO_LONG",
    "WaitedTooLong",
    "place_of",
]

#: How long a run may only wait in all, unless its budget says otherwise.
DEFAULT_MAX_HELD_SECONDS = 3600.0

#: Gives one place for one request; to enter it can take long.
Place = Callable[[], AbstractAsyncContextManager[Any]]


#: The text that a run ends with when it waited for longer than its budget allows.
WAITED_TOO_LONG = "budget: run waited too long"


class WaitedTooLong(TimeoutError):
    """The run waited for longer than ``RunBudget.max_held_seconds`` in all."""

    def __init__(self) -> None:
        super().__init__(WAITED_TOO_LONG)


class _Hold(Enum):
    """What a run does now, as its time limit sees it."""

    #: Something of the run works, so its time goes on.
    WORKS = "works"
    #: Everything only waits; the budget bounds how long that may take.
    WAITS = "waits"
    #: Everything only waits, and one of the waits ends by itself.
    WAITS_BOUNDED = "waits_bounded"


@dataclass
class _Part:
    """What counts at one moment: runs that live, tasks that work, waits that end."""

    live: int = 0
    busy: int = 0
    bounded: int = 0

    def add(self, live: int, busy: int, bounded: int) -> None:
        self.live += live
        self.busy += busy
        self.bounded += bounded

    @property
    def hold(self) -> _Hold:
        if not self.live or self.busy > 0:
            return _Hold.WORKS
        return _Hold.WAITS_BOUNDED if self.bounded else _Hold.WAITS


class SharedTime(Protocol):
    """A budget that several runs share; it says until when it lasts."""

    @property
    def deadline(self) -> float: ...


class RunClock:
    """How long one run only waited, and its limit, which moves by that time.

    Each task of the run is work, except inside of :meth:`waiting`.
    """

    def __init__(
        self,
        shared: RunClock | None = None,
        outer: ToolWork | None = None,
        tool_scope: ToolScope | None = None,
        *,
        max_held_s: float = DEFAULT_MAX_HELD_SECONDS,
    ) -> None:
        """``shared`` is the clock of a budget that several runs have together.

        ``outer`` is the tool of another run that started this one. The host has the
        ``tool_scope`` open around each tool of this run.
        """
        self._shared, self._outer, self._tool_scope = shared, outer, tool_scope
        self._max_held_s = max_held_s
        self._part = _Part()
        self._hold, self._since = _Hold.WORKS, 0.0
        #: All waiting, and the part of it that only the budget ends.
        self._held_s = self._used_s = 0.0
        self._limits: list[asyncio.Timeout] = []
        #: The limits that had not ended when the run last turned.
        self._timed: list[asyncio.Timeout] = []
        self._over: asyncio.Timeout | None = None
        self._begun = False
        self._own: float | None = None
        self._within: SharedTime | None = None
        self._groups: Counter[Hashable] = Counter()

    # --- the time ---

    @property
    def held_s(self) -> float:
        """The seconds until now in which every task of the run only waited."""
        going_on = self._hold is not _Hold.WORKS
        return self._held_s + (_now() - self._since if going_on else 0.0)

    def deadline(self) -> float:
        """When the time to work ends, if nothing waits from now on."""
        own = math.inf if self._own is None else self._own + self.held_s
        return own if self._within is None else min(own, self._within.deadline)

    @asynccontextmanager
    async def limited(
        self, limit: asyncio.Timeout, *, within: SharedTime | None = None
    ) -> AsyncGenerator[asyncio.Timeout]:
        """Run the block, which is one task of the run, under ``limit``.

        ``within`` is the budget that several runs share, if there is one. The first limit
        of a run is that of the whole run; another one inside of it takes it over.
        """
        waited = False
        try:
            async with limit:
                first, self._begun = not self._begun, True
                if first:
                    self._own, self._within = limit.when(), within
                self._limits.append(limit)
                with self.task(live=first):
                    self._set_limits()
                    try:
                        yield limit
                    finally:
                        waited = self._over is limit
                        if limit in self._limits:  # else it was handed over
                            self._limits.remove(limit)
        except TimeoutError as exc:
            if waited:
                raise WaitedTooLong from exc
            raise

    def hand_over(self, limit: asyncio.Timeout) -> float | None:
        """Take ``limit`` off; the next :meth:`limited` block keeps the time of the run."""
        when = limit.when()
        self._limits.remove(limit)
        limit.reschedule(None)
        return when

    # --- what counts ---

    @contextmanager
    def task(self, *, live: bool = False) -> Generator[None]:
        """One more task of the run works in this block."""
        with self._count(live=int(live), busy=1):
            yield

    @contextmanager
    def waiting(self, *, bounded: bool = False) -> Generator[None]:
        """The task only waits in this block; ``bounded`` when the wait ends by itself."""
        with self._count(busy=-1, bounded=int(bounded)):
            yield

    @contextmanager
    def one_of(self, group: Hashable) -> Generator[None]:
        """One of the parts that a task waits for, all at once; they count in its place."""
        more = self._groups[group] > 0
        self._groups[group] += 1
        self._change(busy=int(more))
        try:
            yield
        finally:
            self._groups[group] -= 1
            # The one that ends last leaves its count to the task.
            self._change(busy=-int(self._groups[group] > 0))

    @contextmanager
    def tool(self) -> Generator[None]:
        """A tool works in this block, or it waits for the runs that it started."""
        work = ToolWork(self)
        with nullcontext() if self._tool_scope is None else self._tool_scope(work):
            try:
                yield
            finally:
                work.end()

    @contextmanager
    def _count(
        self, *, live: int = 0, busy: int = 0, bounded: int = 0
    ) -> Generator[None]:
        self._change(live=live, busy=busy, bounded=bounded)
        try:
            yield
        finally:
            self._change(live=-live, busy=-busy, bounded=-bounded)

    def _change(self, *, live: int = 0, busy: int = 0, bounded: int = 0) -> None:
        lived = self._part.live > 0
        self._part.add(live, busy, bounded)
        turned = self._part.hold is not self._hold
        if turned:
            self._turn(self._part.hold)
        if self._outer is not None and (turned or lived != (self._part.live > 0)):
            self._outer.follow(self, self._hold if self._part.live else None)
        if self._shared is not None:
            self._shared._change(live=live, busy=busy, bounded=bounded)

    def _turn(self, hold: _Hold) -> None:
        now, before = _now(), self._hold
        if before is not _Hold.WORKS:
            self._held_s += now - self._since
        if before is _Hold.WAITS:
            self._used_s += now - self._since
            self._over = next((x for x in self._timed if x.expired()), None)
        self._hold, self._since = hold, now
        self._set_limits()

    def _set_limits(self) -> None:
        """Set each limit that has not ended to what holds now."""
        if self._hold is _Hold.WORKS:
            when = self.deadline()
        elif self._hold is _Hold.WAITS:
            when = _now() + self._max_held_s - self._used_s
        else:
            when = math.inf
        self._timed = [limit for limit in self._limits if not limit.expired()]
        for limit in self._timed:
            limit.reschedule(None if when == math.inf else when)


class ToolWork:
    """One tool that is under way, and the runs that it started."""

    def __init__(self, clock: RunClock) -> None:
        self._clock = clock
        self._loop = asyncio.get_running_loop()
        self._runs: dict[RunClock, _Hold] = {}
        self._told = _Hold.WORKS
        self._ended = False

    def follow(self, run: RunClock, hold: _Hold | None) -> None:
        """A run of this tool works or waits; ``None`` when it has ended."""
        if self._ended or asyncio.get_running_loop() is not self._loop:
            return
        if hold is None:
            self._runs.pop(run, None)
        else:
            self._runs[run] = hold
        self._tell()

    def end(self) -> None:
        """The tool is done; a run that it left behind moves nothing any more."""
        self._runs.clear()
        self._tell()
        self._ended = True

    def _tell(self) -> None:
        """Count the tool as waiting while every run that it started only waits."""
        holds = set(self._runs.values())
        if not holds or _Hold.WORKS in holds:
            hold = _Hold.WORKS
        else:
            hold = _Hold.WAITS_BOUNDED if _Hold.WAITS_BOUNDED in holds else _Hold.WAITS
        before, self._told = self._told, hold
        self._clock._change(
            busy=int(before is not _Hold.WORKS) - int(hold is not _Hold.WORKS),
            bounded=int(hold is _Hold.WAITS_BOUNDED)
            - int(before is _Hold.WAITS_BOUNDED),
        )


#: The host's block around one tool, in which it keeps the work for a run it starts.
ToolScope = Callable[[ToolWork], AbstractContextManager[Any]]


def _now() -> float:
    return asyncio.get_running_loop().time()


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
        with self._clock.one_of(ctx.run_id), self._clock.tool():
            return await handler(args)
