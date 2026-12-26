"""Changes to one file of the client, each bound to the text that it starts from."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from meristem.host_ports import ClientCapabilityRefused

__all__ = ["EditRefused", "replaced", "write_from"]

#: How often a file may change under one edit before the model has to look again.
_ATTEMPTS = 3

Read = Callable[[str], Awaitable[str]]
Write = Callable[[dict[str, Any]], Awaitable[Any]]


class EditRefused(ValueError):
    """The edit does not fit the file; the message tells the model what to do."""


def replaced(text: str, old: str, new: str, *, everywhere: bool) -> str:
    """``text`` with ``old`` replaced; ``old`` has to name exactly one place."""
    places = text.count(old) if old else 0
    if places == 0:
        raise EditRefused("old_text is not in the file; read the file again")
    if places > 1 and not everywhere:
        raise EditRefused(
            f"old_text is at {places} places; give more of the text around it, "
            "or set replace_all"
        )
    return text.replace(old, new)


async def _present(read: Read, path: str) -> str | None:
    try:
        return await read(path)
    except ClientCapabilityRefused as refusal:
        if refusal.reason != "not_found":
            raise
        return None


async def write_from(
    path: str, change: Callable[[str | None], str], read: Read, write: Write
) -> None:
    """Write ``change`` of the present text; a file that changed meanwhile is read again.

    The person says yes to one exact change, so another start of it needs another yes.
    """
    for attempt in range(1, _ATTEMPTS + 1):
        before = await _present(read, path)
        params = {"path": path, "content": change(before), "oldText": before}
        try:
            await write(params)
        except ClientCapabilityRefused as refusal:
            if refusal.reason != "file_changed" or attempt == _ATTEMPTS:
                raise
        else:
            return
