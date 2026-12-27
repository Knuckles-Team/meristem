"""The bounded steps behind the client tools: ask, forward, measure, report."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Mapping
from contextlib import AbstractContextManager, nullcontext
from functools import partial
from types import MappingProxyType
from typing import Any

from meristem.harness.client_command import run_client_command
from meristem.harness.client_edits import EditRefused, write_from
from meristem.harness.client_limits import ClientToolLimits
from meristem.host_ports import (
    ClientCapabilityRefused,
    ClientCapabilityTransport,
    HostPorts,
    step_time,
)

__all__ = ["ClientSteps", "PersonWait"]

#: The block of the run loop in which the time of the run stands still.
PersonWait = Callable[[], AbstractContextManager[Any]]

#: What the model reads beside a reason that it would take for a fault of the client.
_SAID: Mapping[str, str] = MappingProxyType(
    {
        "person_refused": (
            "The person read this step and said no. It did not happen. Do not reach the "
            "same in another way. Say that they refused it and ask what they want."
        ),
        "outside_folder": (
            "This path is outside of the folder that the person opened. Only what is "
            "inside of it can be reached. The person was not asked."
        ),
        "permission_denied": (
            "A rule does not allow this step. The person was not asked, and trying it "
            "again does not help."
        ),
    }
)


def _refused(reason: str, limit: str) -> str:
    told = {"error": "client_capability_refused", "reason": reason}
    if reason in _SAID:
        told["said"] = _SAID[reason]
    return json.dumps({**told, "limit": limit} if limit else told)


class ClientSteps:
    """One client session of one run. Waiting for a yes is under no limit here."""

    def __init__(
        self,
        transport: ClientCapabilityTransport,
        limits: ClientToolLimits,
        *,
        run_id: str,
        ports: HostPorts,
        person_wait: PersonWait = nullcontext,
    ) -> None:
        self._transport = transport
        self._person_wait = person_wait
        self._limits = limits
        self._emit = partial(_emit, ports, run_id)

    async def step(
        self,
        method: str,
        params: dict[str, Any],
        work: Callable[[], Awaitable[Any]] | None = None,
    ) -> str:
        """One bounded tool step; ``work`` stands in for the plain forwarded call."""
        size = len(json.dumps(params, ensure_ascii=False).encode("utf-8"))
        outcome, output = "request_limit", ""
        limit = self._limits.setting("request_bytes")
        if size <= self._limits.request_bytes:
            plain = partial(self._forward, method, params)
            outcome, output, limit = await self._settle(work or plain)
        self._emit(method, size, len(output.encode("utf-8")), outcome)
        if outcome == "completed":
            return self._limits.cut(output)
        return _refused(outcome, limit)

    async def _settle(self, work: Callable[[], Awaitable[Any]]) -> tuple[str, str, str]:
        outcome, output, limit = await _settled(work)
        if outcome == "timeout":
            limit = self._limits.setting("timeout_seconds")
        return outcome, output, limit

    async def _forward(self, method: str, params: dict[str, Any]) -> str:
        async with step_time(self._limits.timeout_seconds):
            return await self._transport.call(method, params)

    async def _permit(self, method: str, params: dict[str, Any]) -> None:
        """Wait for the yes; the time of the run stands still meanwhile."""
        with self._person_wait():
            await self._transport.permit(method, params)

    async def _effect(self, method: str, params: dict[str, Any]) -> str:
        await self._permit(method, params)
        return await self._forward(method, params)

    async def write(
        self, path: str, asked: dict[str, Any], change: Callable[[str | None], str]
    ) -> str:
        async def read(name: str) -> str:
            return await self._effect("fs/read_text_file", {"path": name})

        async def work() -> str:
            write = partial(self._effect, "fs/write_text_file")
            await write_from(path, change, read, write)
            return f"written: {path}"

        try:
            return await self.step("fs/write_text_file", asked, work)
        except EditRefused as refusal:
            return json.dumps({"error": "edit_refused", "reason": str(refusal)})

    async def change(self, method: str, params: dict[str, Any]) -> str:
        """One step that is a single call on the client and may need a yes first."""
        return await self.step(method, params, partial(self._effect, method, params))

    async def command(self, asked: dict[str, Any]) -> str:
        """One command, from the yes to the end of its output."""
        params = {**asked, "outputByteLimit": self._limits.output_bytes}

        async def work() -> str:
            await self._permit("terminal/create", params)
            return await run_client_command(self._transport, params, self._limits)

        return await self.step("terminal/create", params, work)


async def _settled(work: Callable[[], Awaitable[Any]]) -> tuple[str, str, str]:
    """The outcome, the answer, and the setting of a limit that was reached."""
    try:
        output = await work()
    except ClientCapabilityRefused as exc:
        return exc.reason, "", exc.limit
    except TimeoutError:
        # The host may have dispatched the effect. Do not retry or claim rollback.
        return "timeout", "", ""
    except EditRefused:
        raise
    except Exception:
        return "transport_error", "", ""
    if not isinstance(output, str):
        return "invalid_response", "", ""
    return "completed", output, ""


def _emit(
    ports: HostPorts, run_id: str, method: str, asked: int, told: int, outcome: str
) -> None:
    ports.emit_run_event(
        {
            "type": "client_capability",
            "run_id": run_id,
            "method": method,
            "request_bytes": asked,
            "output_bytes": told,
            "outcome": outcome,
        }
    )
