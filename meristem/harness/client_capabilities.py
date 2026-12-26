"""In-run client tools: apply host selection and limits without local effects."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from contextlib import nullcontext
from typing import Any

from pydantic_ai.toolsets import FunctionToolset

from meristem.harness.client_edits import EditRefused, replaced
from meristem.harness.client_limits import ClientToolLimits
from meristem.harness.client_steps import ClientSteps, PersonWait
from meristem.host_ports import (
    ClientCapabilityRefused,
    ClientCapabilityTransport,
    HostPorts,
)

__all__ = ["ClientCapabilityToolset", "ClientToolLimits"]


#: The client tools that change nothing.
_READS = frozenset({"read_file", "list_files", "search_files"})


class ClientCapabilityToolset(FunctionToolset[Any]):
    """Forward only host-selected tools over one already bound client session.

    Listing, search and patch are explicit host extensions; the host must refuse them
    when the connected client did not declare those capabilities. No ACP
    client capability, permission, or workspace grant is inferred here.
    """

    def __init__(
        self,
        transport: ClientCapabilityTransport | None,
        selected: tuple[str, ...],
        *,
        limits: ClientToolLimits | None = None,
        run_id: str,
        ports: HostPorts,
        person_wait: PersonWait = nullcontext,
    ) -> None:
        super().__init__()
        if transport is None:
            raise ClientCapabilityRefused("client_disconnected")
        self._steps = ClientSteps(
            transport,
            limits or ClientToolLimits(),
            run_id=run_id,
            ports=ports,
            person_wait=person_wait,
        )
        available: dict[str, Callable[..., Awaitable[str]]] = {
            "read_file": self.read_file,
            "list_files": self.list_files,
            "search_files": self.search_files,
            "apply_patch": self.apply_patch,
            "edit_file": self.edit_file,
            "write_file": self.write_file,
            "run_command": self.run_command,
        }
        if len(set(selected)) != len(selected) or set(selected) - available.keys():
            raise ValueError("unknown or duplicate client tool selection")
        for name in selected:
            only_reads = {"read_only": name in _READS}
            self.add_function(available[name], name=name, metadata=only_reads)

    async def read_file(
        self, path: str, line: int | None = None, limit: int | None = None
    ) -> str:
        """Read text from the connected client's workspace.

        ``line`` is the first line to read, counted from 1, and ``limit`` how many lines.
        A person may be asked before a file that holds secrets is read.
        """
        wanted = {"path": path, "line": line, "limit": limit}
        params = {key: value for key, value in wanted.items() if value is not None}
        return await self._steps.change("fs/read_text_file", params)

    async def list_files(self, path: str = ".") -> str:
        """List the files below a folder of the client's workspace."""
        return await self._steps.step("fs/list_files", {"path": path})

    async def search_files(self, pattern: str) -> str:
        """Search the text of the client's files for a regular expression."""
        return await self._steps.step("fs/search_files", {"pattern": pattern})

    async def apply_patch(self, patch: str) -> str:
        """Submit a patch for host approval and client application."""
        method, params = "fs/apply_patch", {"patch": patch}
        return await self._steps.change(method, params)

    async def edit_file(
        self, path: str, old_text: str, new_text: str, replace_all: bool = False
    ) -> str:
        """Replace ``old_text``, which has to be in the file exactly once, by ``new_text``.

        With ``replace_all`` every place is replaced. A person may be asked first.
        """

        def change(before: str | None) -> str:
            if before is None:
                raise EditRefused("there is no such file; use write_file for a new one")
            return replaced(before, old_text, new_text, everywhere=replace_all)

        asked = {"path": path, "old_text": old_text, "new_text": new_text}
        return await self._steps.write(path, asked, change)

    async def write_file(self, path: str, content: str) -> str:
        """Submit the whole text of a file for host approval and client writing."""
        return await self._steps.write(
            path, {"path": path, "content": content}, lambda _before: content
        )

    async def run_command(self, command: str, args: list[str] | None = None) -> str:
        """Run a command in the client's workspace and return what it printed.

        A person may be asked first. The last line says how the command ended.
        """
        return await self._steps.command({"command": command, "args": args or []})
