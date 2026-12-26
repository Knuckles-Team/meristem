"""Ready functions for the programs of a run (MERISTEM-RUN-R037.5).

A model that writes the same loop each time writes the same faults, and pays for each
character. These functions are part of every worker. They are text for the interpreter:
they run inside of it, and a tool that they call is called in the usual way.
"""

from __future__ import annotations

__all__ = ["HELPERS", "HELPER_NAMES", "HELPER_TEXT", "HELPER_TYPES"]

#: What the interpreter gets before the first program.
HELPERS = """
import asyncio as _asyncio

_LISTS = ('items', 'results', 'rows', 'data', 'records', 'entries')
_NEXT = ('next_cursor', 'next_page', 'next_start', 'next_offset', 'next', 'cursor',
         'nextPageToken', 'next_page_token', 'nextCursor')
_MORE = ('has_more', 'hasMore', 'more', 'has_next')

def rows(answer):
    if isinstance(answer, list):
        return answer
    if not isinstance(answer, dict):
        return []
    for name in _LISTS:
        if isinstance(answer.get(name), list):
            return answer[name]
    found = []
    for part in answer.values():
        inner = rows(part)
        if len(inner) > len(found):
            found = inner
    return found

def _after(answer, at, got, numbered):
    if isinstance(answer, dict):
        for name in _NEXT:
            if name in answer:
                following = answer[name]
                return None if following is False or following == '' else following
        for name in _MORE:
            if answer.get(name) is False:
                return None
    if isinstance(at, int):
        return at + 1 if numbered else at + got
    return None

async def all_pages(call, start=None, most=1000):
    found = []
    at = start
    seen = []
    while at not in seen:
        seen.append(at)
        try:
            answer = await call(at)
        except Exception as error:
            if not found:
                raise
            print('all_pages stopped after ' + str(len(found)) + ' rows: ' + str(error))
            break
        page = rows(answer)
        found.extend(page)
        if len(found) >= most:
            print('all_pages stopped at its bound of ' + str(most) + ' rows')
            return found[:most]
        following = _after(answer, at, len(page), start == 1)
        if following is None or not page:
            break
        at = following
    return found

async def attempt(call):
    try:
        return await call
    except Exception as error:
        return {'error': str(error)}

async def _begun(call):
    return await attempt(call())

async def many(calls, at_once=8):
    done = []
    calls = list(calls)
    for begin in range(0, len(calls), at_once):
        done.extend(await _asyncio.gather(*[_begun(c) for c in calls[begin:begin + at_once]]))
    return done

def field(row, name):
    for part in str(name).split('.'):
        if isinstance(row, dict):
            row = row.get(part)
        elif isinstance(row, list) and part.isdigit() and int(part) < len(row):
            row = row[int(part)]
        else:
            return None
    return row

def pick(items, *names):
    return [{name: field(row, name) for name in names} for row in rows(items)]

def join(left, right, key, right_key=None):
    by = {}
    for row in rows(right):
        by.setdefault(str(field(row, right_key or key)), []).append(row)
    return [{**other, **row} for row in rows(left) for other in by.get(str(field(row, key)), [])]

def table(items, *names):
    items = rows(items)
    if not names and items:
        names = list(items[0])
    def cell(value):
        return '' if value is None else str(value).replace('|', '/').replace(chr(10), ' ')
    lines = ['| ' + ' | '.join(names) + ' |', '|' + ' --- |' * len(names)]
    for row in items:
        lines.append('| ' + ' | '.join([cell(field(row, name)) for name in names]) + ' |')
    return chr(10).join(lines)
"""

HELPER_NAMES = (
    "rows",
    "all_pages",
    "attempt",
    "many",
    "field",
    "pick",
    "join",
    "table",
)

#: The same functions for the check of the types before a program runs.
HELPER_TYPES = """
from collections.abc import Awaitable, Callable, Iterable

def rows(answer: Any) -> list[Any]: ...
async def all_pages(call: Callable[[Any], Awaitable[Any]], start: Any = None, most: int = 1000) -> list[Any]: ...
async def attempt(call: Awaitable[Any]) -> Any: ...
async def many(calls: Iterable[Callable[[], Awaitable[Any]]], at_once: int = 8) -> list[Any]: ...
def field(row: Any, name: str) -> Any: ...
def pick(items: Any, *names: str) -> list[dict[str, Any]]: ...
def join(left: Any, right: Any, key: str, right_key: str | None = None) -> list[dict[str, Any]]: ...
def table(items: Any, *names: str) -> str: ...
"""

#: What the model reads about them: one line each.
HELPER_TEXT = """\
These functions are ready, do not write them yourself:
- `rows(answer)`: the list inside of an answer.
- `await all_pages(lambda at: tool(cursor=at), start=None, most=1000)`: the rows of all pages. `start` is the first cursor, page (1) or offset (0).
- `await many([lambda x=x: tool(id=x) for x in ids], at_once=8)`: many calls side by side, results in order; a failed one is `{'error': text}`.
- `await attempt(tool(...))`: the answer, or `{'error': text}`.
- `pick(items, 'id', 'user.name')`, `join(left, right, 'id', 'user_id')`, `table(items, 'id', 'name')`: choose fields, join two lists, a table for the answer. `field(row, 'user.name')`: one value or None.
Do the whole task in one program where you can: call, choose, join, and end with only what the answer needs."""
