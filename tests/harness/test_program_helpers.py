"""The ready functions of a program do what their one line says (MERISTEM-RUN-R037.5)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

import pytest

from meristem.harness.program_helpers import (
    HELPER_NAMES,
    HELPER_TEXT,
    HELPER_TYPES,
    HELPERS,
)
from meristem.runtime.program_pool import ProgramWorkers, RunWorkers

pytestmark = pytest.mark.spec("MERISTEM-RUN-R037.5")
Ask = Callable[..., Awaitable[Any]]


@pytest.fixture
async def workers() -> AsyncIterator[ProgramWorkers]:
    pool = ProgramWorkers()
    yield pool
    await pool.stop()


async def _said(
    workers: ProgramWorkers, program: str, **functions: Any
) -> tuple[Any, str]:
    """What ``program`` answers in a closed worker, and what it printed."""
    printed: list[str] = []
    async with (
        RunWorkers(workers, HELPERS, HELPER_TYPES) as run,
        run.checkout() as session,
    ):
        answer = await session.feed_run(
            program,
            external_lookup=functions,
            print_callback=lambda _stream, text: printed.append(text),
        )
    return answer, "".join(printed)


def _paged(style: str, asked: list[Any]) -> Ask:
    """A list of seven rows in pages of three, as different services give it."""
    rows = [{"id": number} for number in range(7)]

    async def page(at: Any = None) -> Any:
        asked.append(at)
        if style == "cursor":
            begin = int(at or 0)
            following = str(begin + 3) if begin + 3 < 7 else None
            return {"items": rows[begin : begin + 3], "next_cursor": following}
        if style == "number":
            return {"data": {"entries": rows[(at - 1) * 3 : at * 3]}}
        if style == "offset":
            return rows[at : at + 3]
        if style == "stuck":
            return {"items": rows[:3], "next": "same"}
        return {"items": rows[at : at + 3], "has_more": at + 3 < 7}

    return page


@pytest.mark.parametrize(
    ("style", "start", "asked"),
    [
        ("cursor", None, [None, "3", "6"]),
        ("number", 1, [1, 2, 3, 4]),
        ("offset", 0, [0, 3, 6, 7]),
        ("more", 0, [0, 3, 6]),
    ],
)
async def test_all_pages_of_a_list_are_read_up_to_the_bound(
    workers: ProgramWorkers, style: str, start: Any, asked: list[Any]
) -> None:
    seen: list[Any] = []
    program = "await all_pages(lambda at: page(at=at), start={}, most={})"
    page = _paged(style, seen)
    found, printed = await _said(workers, program.format(start, 100), page=page)
    assert ([row["id"] for row in found], printed) == (list(range(7)), "")
    assert seen == asked
    found, printed = await _said(workers, program.format(start, 4), page=page)
    assert [row["id"] for row in found] == [0, 1, 2, 3]
    assert "stopped at its bound of 4 rows" in printed


async def test_a_cursor_that_stays_the_same_ends_the_reading(
    workers: ProgramWorkers,
) -> None:
    seen: list[Any] = []
    await _said(
        workers, "await all_pages(lambda at: page(at=at))", page=_paged("stuck", seen)
    )
    assert seen == [None, "same"]


async def test_a_page_that_fails_keeps_the_pages_before_it_and_says_so(
    workers: ProgramWorkers,
) -> None:
    async def page(at: int) -> list[int]:
        if at:
            raise ValueError("the service is gone")
        return [1, 2]

    program = "await all_pages(lambda at: page(at=at), start={})"
    found, printed = await _said(workers, program.format(0), page=page)
    assert found == [1, 2]
    assert "stopped after 2 rows: the service is gone" in printed
    # Nothing was read at all: that is a fault and no empty list.
    with pytest.raises(Exception, match="the service is gone"):
        await _said(workers, program.format(5), page=page)


async def test_many_calls_keep_their_bound_and_order(workers: ProgramWorkers) -> None:
    now = most = 0

    async def one(n: int) -> int:
        nonlocal now, most
        now += 1
        most = max(now, most)
        await asyncio.sleep(0.02 if n % 2 else 0.001)
        now -= 1
        if n == 4:
            raise ValueError("no such row")
        return n * 10

    program = "await many([lambda n=n: one(n=n) for n in range(7)], at_once=3)"
    found, _ = await _said(workers, program, one=one)
    assert found == [0, 10, 20, 30, {"error": "no such row"}, 50, 60]
    assert most == 3


async def test_lists_are_picked_joined_and_shown(workers: ProgramWorkers) -> None:
    program = """
people = {'items': [{'id': 1, 'user': {'name': 'A|b'}}, {'id': 2, 'user': None}]}
orders = [{'person': '1', 'sum': 5}, {'person': 1, 'sum': 6}, {'person': 9, 'sum': 7}]
[pick(people, 'id', 'user.name'),
 [[row['id'], row['sum']] for row in join(people, orders, 'id', 'person')],
 table(people, 'id', 'user.name'),
 rows({'a': {'rows': [1]}}), rows('text'), field([{'x': 3}], '0.x')]
"""
    [picked, joined, shown, inner, none, deep], _ = await _said(workers, program)
    assert picked == [{"id": 1, "user.name": "A|b"}, {"id": 2, "user.name": None}]
    assert joined == [[1, 5], [1, 6]]
    assert shown == "| id | user.name |\n| --- | --- |\n| 1 | A/b |\n| 2 |  |"
    assert (inner, none, deep) == ([1], [], 3)


async def test_an_error_is_a_value(workers: ProgramWorkers) -> None:
    async def fails() -> None:
        raise ValueError("no right for this")

    found, _ = await _said(workers, "await attempt(fails())", fails=fails)
    assert found == {"error": "no right for this"}


def test_each_ready_function_is_told_and_typed() -> None:
    for name in HELPER_NAMES:
        assert f"def {name}(" in HELPERS
        assert f"def {name}(" in HELPER_TYPES
        assert f"{name}(" in HELPER_TEXT
