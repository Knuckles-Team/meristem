"""The workers of the programs of a host (MERISTEM-RUN-R037.1).

The host keeps one pool for all its runs. A worker serves one session, and it gets no
program before it is closed.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext
from typing import Any

from pydantic_monty import AsyncMonty

from meristem.core import program_worker

__all__ = [
    "ClosedSession",
    "ProgramToolUnavailable",
    "ProgramWorkers",
    "RunWorkers",
    "workers_of",
]

#: What encloses the time in which a program has no worker yet.
type Waits = Callable[[], AbstractContextManager[None]]


class ProgramToolUnavailable(RuntimeError):
    """No program can run here, so a run with tools does not start."""

    code = "PROGRAM_TOOL_UNAVAILABLE"

    def __init__(self, why: str) -> None:
        super().__init__(f"{self.code}: {why}")


#: Who takes the collector of printed text of the program that begins now, or ``None``.
type Printing = Callable[[], Callable[[Any], None] | None]


class _HeardSession:
    """A session that shows the collector of printed text while a program runs."""

    def __init__(self, session: Any, printing: Printing) -> None:
        self._session, self._printing = session, printing

    def __getattr__(self, name: str) -> Any:
        return getattr(self._session, name)

    def feed_start(self, *args: Any, print_callback: Any, **more: Any) -> Any:
        """Begin a program."""
        if (hears := self._printing()) is not None:
            hears(print_callback)
        return self._session.feed_start(*args, print_callback=print_callback, **more)


class ClosedSession:
    """One worker for one session: it goes in no program before it is sealed."""

    def __init__(
        self, session: Any, source: str, waits: Waits, printing: Printing
    ) -> None:
        self._session, self._source, self._waits = session, source, waits
        self._printing = printing

    async def __aenter__(self) -> Any:
        # Until it has a worker, the program waits as a run waits for a place.
        with self._waits():
            return _HeardSession(await self._closed(), self._printing)

    async def _closed(self) -> Any:
        try:
            return await self._begun()
        except Exception as error:
            why = f"the worker can not be closed ({error})"
            raise ProgramToolUnavailable(why) from error

    async def _begun(self) -> Any:
        session = await self._session.__aenter__()
        try:
            await session.feed_run(self._source, skip_type_check=True)
            program_worker.seal(session.worker_pid)
        except BaseException:
            await self._session.__aexit__(None, None, None)
            raise
        return session

    async def __aexit__(self, *error: Any) -> None:
        await self._session.__aexit__(*error)


class ProgramWorkers:
    """The pool of this process. A worker serves one session, and then it ends.

    So nothing of one person can reach another. New workers are started ahead: a start
    takes a part of a second. The host says how many programs may run at the same time.
    """

    def __init__(self) -> None:
        self._ready, self._most = 1, 64
        self._pool: Any = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._opening = asyncio.Lock()
        self._missing: dict[str, str] | None = None

    async def missing(self) -> dict[str, str]:
        """Each layer that is missing here, with the reason; looked at once."""
        if self._missing is None:
            self._missing = await asyncio.to_thread(program_worker.missing_layers)
        return self._missing

    async def require(self, layers: tuple[str, ...]) -> None:
        """Refuse where no program can run, or where a demanded layer is missing."""
        if program_worker.worker_path() is None:
            raise ProgramToolUnavailable("the worker is not installed")
        missing = await self.missing()
        # Where there is a filter, no program runs without it.
        demanded = {*layers, *program_worker.always_there()} & missing.keys()
        lacking = [name for name in program_worker.LAYERS if name in demanded]
        if lacking:
            why = "; ".join(f"{name}: {missing[name]}" for name in lacking)
            raise ProgramToolUnavailable(f"a layer is missing ({why})")

    async def start(self, *, ready: int, most: int) -> None:
        """Keep ``ready`` workers ahead, and at most ``most`` at the same time."""
        await self.stop()
        self._ready, self._most = ready, max(most, ready)
        await self.pool()

    async def stop(self) -> None:
        """End all workers."""
        pool, self._pool = self._pool, None
        if pool is not None and self._loop is asyncio.get_running_loop():
            await pool.__aexit__(None, None, None)

    async def pool(self) -> Any:
        """The open pool of the present event loop."""
        loop = asyncio.get_running_loop()
        if self._loop is not loop:
            # The workers of an event loop that is gone ended with its pipes.
            self._pool, self._loop, self._opening = None, loop, asyncio.Lock()
        async with self._opening:
            if self._pool is None:
                path = program_worker.worker_path()
                if path is None:
                    raise ProgramToolUnavailable("the worker is not installed")
                pool = AsyncMonty(
                    binary_path=path,
                    min_processes=self._ready,
                    max_processes=self._most,
                    pre_warm=self._ready,
                    max_checkouts_per_worker=1,
                )
                self._pool = await pool.__aenter__()
        return self._pool


class RunWorkers:
    """What one run gets of the pool: each session begins with the ready functions."""

    def __init__(
        self,
        workers: ProgramWorkers,
        source: str,
        types: str,
        waits: Waits = nullcontext,
        printing: Printing = lambda: None,
    ) -> None:
        self._printing = printing
        self._workers, self._waits = workers, waits
        self._source, self._types = source, types

    async def __aenter__(self) -> RunWorkers:
        with self._waits():
            self._pool = await self._workers.pool()
        return self

    async def __aexit__(self, *error: Any) -> None:
        """The pool stays open for the next run."""

    def checkout(self, **settings: Any) -> ClosedSession:
        if (types := settings.get("type_check_stubs")) is not None:
            settings["type_check_stubs"] = f"{types}\n{self._types}"
        return ClosedSession(
            self._pool.checkout(**settings), self._source, self._waits, self._printing
        )


def workers_of(ports: Any) -> ProgramWorkers:
    """The workers of the host; one that bound none keeps those made here."""
    bound: ProgramWorkers | None = ports.program_workers
    if bound is None:
        bound = ports.program_workers = ProgramWorkers()
    return bound
