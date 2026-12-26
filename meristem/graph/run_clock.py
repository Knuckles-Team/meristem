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

from meristem.harness.program_calls import OpenPrograms

__all__ = [
    "ClockedModel",
    "DEFAULT_MAX_HELD_SECONDS",
    "ClockedTools",
    "OPEN_TOO_LONG",
    "PlacedModel",
    "RunClock",
    "RunOverdue",
    "Spent",
    "ToolScope",
    "ToolWork",
    "WAITED_TOO_LONG",
    "Wait",
    "require_seconds",
    "place_of",
]

#: How long a run may only wait in all, unless its budget says otherwise.
DEFAULT_MAX_HELD_SECONDS = 3600.0

#: Gives one place for one request; to enter it can take long.
Place = Callable[[], AbstractAsyncContextManager[Any]]


#: The text that a run ends with when it waited for longer than its budget allows.
WAITED_TOO_LONG = "budget: run waited too long"


#: And when it was open for longer than its budget allows, whatever it did.
OPEN_TOO_LONG = "budget: run was open too long"


class RunOverdue(TimeoutError):
    """A bound of the run other than its time to work ended it; the text says which."""


def require_seconds(name: str, value: Any) -> None:
    """Refuse what is no time: the event loop itself fails at a deadline that is no number.

    Raises:
        ValueError: ``value`` is not a finite number of seconds, zero at least.
    """
    number = isinstance(value, int | float) and not isinstance(value, bool)
    if not (number and math.isfinite(value) and value >= 0):
        raise ValueError(f"{name} must be a finite number of seconds, zero at least")


class Wait(Enum):
    """What a task waits for."""

    #: A place at the model; the budget of the run bounds it.
    PLACE = "place"
    #: A person; the time limit of the step ends it.
    PERSON = "person"
    #: A run of its own, started for a step; it has its own limits.
    RUN = "run"
    #: Tasks of the same run, which count for themselves.
    TASKS = "tasks"


#: Waits that something else ends, so that the limit for a place does not.
_BOUNDED = frozenset({Wait.PERSON, Wait.RUN})


@dataclass(frozen=True)
class Spent:
    """The time that a run used before it was restored."""

    open_s: float = 0.0
    place_s: float = 0.0


class _Hold(Enum):
    """What a run does now, as its time limit sees it."""

    #: Something of the run works, so its time goes on.
    WORKS = "works"
    #: Nothing works, and something waits for a place.
    PLACE = "place"
    #: Everything only waits for persons, or for runs with limits of their own.
    PERSON = "person"


@dataclass
class _Part:
    """What counts at one moment: runs that live, tasks that work, and what others wait for."""

    live: int = 0
    busy: int = 0
    places: int = 0
    people: int = 0

    def add(self, live: int, busy: int, places: int, people: int) -> None:
        self.live += live
        self.busy += busy
        self.places += places
        self.people += people

    @property
    def hold(self) -> _Hold:
        if not self.live or self.busy > 0:
            return _Hold.WORKS
        # An approval beside it does not make a place that is never given wait on.
        only_people = self.people and not self.places
        return _Hold.PERSON if only_people else _Hold.PLACE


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
        max_open_s: float | None = None,
        spent: Spent | None = None,
    ) -> None:
        """``shared`` is the clock of a budget that several runs have together.

        ``outer`` is the tool of another run that started this one. The host has the
        ``tool_scope`` open around each tool of this run. ``max_open_s`` bounds work and
        waiting together. ``spent`` is what the run used before it was restored.
        """
        self._shared, self._outer, self._tool_scope = shared, outer, tool_scope
        self._max_held_s, self._max_open_s = max_held_s, max_open_s
        self._spent = spent or Spent()
        self._part = _Part()
        self._hold, self._since = _Hold.WORKS, 0.0
        #: All waiting, and the part of it that was for a place.
        self._held_s = self._place_s = 0.0
        self._limits: list[asyncio.Timeout] = []
        #: What it means when a limit ends; empty for the end of the time to work.
        self._meaning: dict[asyncio.Timeout, str] = {}
        self._begun: float | None = None
        self._own: float | None = None
        self._within: SharedTime | None = None
        self._groups: Counter[Hashable] = Counter()

    # --- the time ---

    @property
    def held_s(self) -> float:
        """The seconds until now in which every task of the run only waited."""
        going_on = self._hold is not _Hold.WORKS
        return self._held_s + (_now() - self._since if going_on else 0.0)

    def spent(self) -> Spent:
        """What the run used until now, for a checkpoint."""
        now = _now()
        waits = now - self._since if self._hold is _Hold.PLACE else 0.0
        opened = 0.0 if self._begun is None else now - self._begun
        return Spent(
            self._spent.open_s + opened, self._spent.place_s + self._place_s + waits
        )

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
        meaning = ""
        try:
            async with limit:
                first = self._begun is None
                if first:
                    self._begun = _now()
                    self._own, self._within = limit.when(), within
                self._limits.append(limit)
                with self.task(live=first):
                    self._set_limits()
                    try:
                        yield limit
                    finally:
                        meaning = self._meaning.pop(limit, "")
                        if limit in self._limits:  # else it was handed over
                            self._limits.remove(limit)
        except TimeoutError as exc:
            if meaning:
                raise RunOverdue(meaning) from exc
            raise

    def hand_over(self, limit: asyncio.Timeout) -> float | None:
        """Take ``limit`` off; the next :meth:`limited` block keeps the time of the run."""
        when = limit.when()
        self._limits.remove(limit)
        self._meaning.pop(limit, None)
        limit.reschedule(None)
        return when

    # --- what counts ---

    @contextmanager
    def task(self, *, live: bool = False) -> Generator[None]:
        """One more task of the run works in this block."""
        with self._count(live=int(live), busy=1):
            yield

    @contextmanager
    def waiting(self, wait: Wait = Wait.PLACE) -> Generator[None]:
        """The task only waits in this block, for what ``wait`` says."""
        places, people = int(wait is Wait.PLACE), int(wait in _BOUNDED)
        with self._count(busy=-1, places=places, people=people):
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
    def _count(self, **counts: int) -> Generator[None]:
        self._change(**counts)
        try:
            yield
        finally:
            self._change(**{name: -count for name, count in counts.items()})

    def _change(
        self, *, live: int = 0, busy: int = 0, places: int = 0, people: int = 0
    ) -> None:
        lived = self._part.live > 0
        self._part.add(live, busy, places, people)
        turned = self._part.hold is not self._hold
        if turned:
            self._turn(self._part.hold)
        if self._outer is not None and (turned or lived != (self._part.live > 0)):
            self._outer.follow(self, self._hold if self._part.live else None)
        if self._shared is not None:
            self._shared._change(live=live, busy=busy, places=places, people=people)

    def _turn(self, hold: _Hold) -> None:
        now, before = _now(), self._hold
        if before is not _Hold.WORKS:
            self._held_s += now - self._since
        if before is _Hold.PLACE:
            self._place_s += now - self._since
        self._hold, self._since = hold, now
        self._set_limits()

    def _set_limits(self) -> None:
        """Set each limit that has not ended to what holds now."""
        when, meaning = min(self._end_of_hold(), self._end_of_run())
        for limit in self._limits:
            if not limit.expired():
                self._meaning[limit] = meaning
                limit.reschedule(None if when == math.inf else when)

    def _end_of_hold(self) -> tuple[float, str]:
        """When what the run does now has to end, and what that end means."""
        if self._hold is _Hold.WORKS:
            return self.deadline(), ""
        if self._hold is _Hold.PERSON:
            return math.inf, ""
        left = self._max_held_s - self._spent.place_s - self._place_s
        return self._since + left, WAITED_TOO_LONG

    def _end_of_run(self) -> tuple[float, str]:
        """When the run has to end, whatever it does."""
        if self._max_open_s is None or self._begun is None:
            return math.inf, OPEN_TOO_LONG
        return self._begun + self._max_open_s - self._spent.open_s, OPEN_TOO_LONG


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
            hold = _Hold.PLACE if _Hold.PLACE in holds else _Hold.PERSON
        before, self._told = self._told, hold
        self._clock._change(
            busy=int(before is not _Hold.WORKS) - int(hold is not _Hold.WORKS),
            places=int(hold is _Hold.PLACE) - int(before is _Hold.PLACE),
            people=int(hold is _Hold.PERSON) - int(before is _Hold.PERSON),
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

    def __init__(self, clock: RunClock, programs: OpenPrograms | None = None) -> None:
        self._clock = clock
        self._programs = OpenPrograms() if programs is None else programs

    def _group(self, ctx: RunContext[Any], call: ToolCallPart) -> Hashable:
        program = self._programs.around(ctx, call)
        return ctx.run_id if program is None else (ctx.run_id, program.call_id)

    async def wrap_tool_execute(
        self,
        ctx: RunContext[Any],
        *,
        call: ToolCallPart,
        tool_def: ToolDefinition,
        args: dict[str, Any],
        handler: WrapToolExecuteHandler,
    ) -> Any:
        # The first call inside of a program counts in the place of the program, which
        # only waits for it.
        with self._clock.one_of(self._group(ctx, call)), self._clock.tool():
            return await handler(args)
