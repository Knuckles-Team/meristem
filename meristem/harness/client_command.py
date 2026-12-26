"""One command on the client: allowed, run to its end, read, released.

The model gets what the command printed and how it ended, also when a limit ended it.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Mapping
from typing import Any

from meristem.harness.client_limits import ClientToolLimits
from meristem.host_ports import ClientCapabilityRefused, ClientCapabilityTransport

__all__ = ["run_client_command"]

logger = logging.getLogger(__name__)


async def run_client_command(
    transport: ClientCapabilityTransport,
    params: Mapping[str, Any],
    limits: ClientToolLimits,
) -> str:
    """The output of one command whose start the caller was allowed."""
    terminal = await _start(transport, params, limits)
    try:
        ended = await _wait(transport, terminal, limits)
        async with asyncio.timeout(limits.timeout_seconds):
            answer = json.loads(await transport.call("terminal/output", terminal))
        return _said(answer, ended, limits)
    finally:
        await _release(transport, terminal, limits)


async def _start(
    transport: ClientCapabilityTransport,
    params: Mapping[str, Any],
    limits: ClientToolLimits,
) -> dict[str, str]:
    async with asyncio.timeout(limits.timeout_seconds):
        started = json.loads(await transport.call("terminal/create", params))
    name = started.get("terminalId") if isinstance(started, dict) else None
    if not isinstance(name, str) or not name:
        raise ClientCapabilityRefused("outcome_unknown")
    return {"terminalId": name}


async def _release(
    transport: ClientCapabilityTransport,
    terminal: Mapping[str, str],
    limits: ClientToolLimits,
) -> None:
    """Let go of the command; this also ends one that still runs in a stopped run."""
    try:
        async with asyncio.timeout(limits.timeout_seconds):
            await transport.call("terminal/release", terminal)
    except (ClientCapabilityRefused, TimeoutError):
        # What the command printed is already read and still reaches the model.
        logger.warning("the client did not release a finished command", exc_info=True)


async def _wait(
    transport: ClientCapabilityTransport,
    terminal: Mapping[str, str],
    limits: ClientToolLimits,
) -> bool:
    """Whether the command ended by itself; one that did not is ended here."""
    try:
        async with asyncio.timeout(limits.command_seconds):
            await transport.call("terminal/wait_for_exit", terminal)
    except TimeoutError:
        async with asyncio.timeout(limits.timeout_seconds):
            await transport.call("terminal/kill", terminal)
        return False
    return True


def _said(answer: Mapping[str, Any], ended: bool, limits: ClientToolLimits) -> str:
    """The text of the command, then the line that says how it ended."""
    text = str(answer.get("output") or "")
    if answer.get("truncated"):
        text = f"[earlier output cut; limit {limits.setting('output_bytes')}]\n{text}"
    if not ended:
        setting = limits.setting("command_seconds")
        end = f"ended after {limits.command_seconds:g} s; limit {setting}"
    else:
        end = _ending(answer.get("exitStatus") or {})
    return f"{text.rstrip()}\n[{end}]".lstrip()


def _ending(status: Mapping[str, Any]) -> str:
    if status.get("signal"):
        return f"ended by signal {status['signal']}"
    code = status.get("exitCode")
    return "ended, exit code unknown" if code is None else f"exit code {code}"
