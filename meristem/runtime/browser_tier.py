"""CONCEPT:MERISTEM-ECO.toolkit.browser-agent-tier — Optional browser-agent tier for the developer-workspace runtime.

A pluggable :class:`BrowserDriver` lets the SWE agent issue ``BrowseAction``s (navigate a docs
page, reproduce a web bug) without dragging playwright/browsergym into the core edit→test
critical path. The default :class:`NullBrowserDriver` returns a clear "not provisioned"
observation, so the action surface exists everywhere and a real driver (e.g. the agent-browser
skill) is wired in only where browsing is actually needed. ``BrowseAction`` is gated by
``ActionPolicy`` as ``workspace.browse`` (OS-5.24).
"""

from __future__ import annotations

import ipaddress
from typing import Protocol, runtime_checkable
from urllib.parse import urlparse

from .events import BrowseAction, BrowserObservation


def _is_private_or_internal(url: str) -> bool:
    """Return True if *url* resolves to a private / internal / cloud-metadata address."""
    try:
        parsed = urlparse(url)
        host = parsed.hostname or ""
        if not host:
            return True
        # Direct IP check
        try:
            addr = ipaddress.ip_address(host)
            return addr.is_private or addr.is_loopback or addr.is_link_local
        except ValueError:
            pass
        # Block cloud metadata IPs
        if host.endswith(".compute.internal") or host in (
            "169.254.169.254",
            "metadata.google.internal",
            "169.254.170.2",
        ):
            return True
    except (ValueError, IndexError, AttributeError):
        return True
    return False


@runtime_checkable
class BrowserDriver(Protocol):
    async def browse(self, action: BrowseAction) -> BrowserObservation: ...


class NullBrowserDriver:
    """The always-available floor: advertises the tier but performs no browsing."""

    name = "null"

    async def browse(self, action: BrowseAction) -> BrowserObservation:
        # Validate the URL before forwarding to any browser driver.
        if not action.url:
            return BrowserObservation(url=action.url, error="browse URL is empty")
        parsed = urlparse(action.url)
        if parsed.scheme not in ("http", "https"):
            return BrowserObservation(
                url=action.url,
                error="browse requires http or https scheme",
            )
        if _is_private_or_internal(action.url):
            return BrowserObservation(
                url=action.url,
                error="browse blocked: URL resolves to private/internal/cloud-metadata address",
            )
        return BrowserObservation(
            url=action.url,
            error="browser tier not provisioned (attach a BrowserDriver to enable ECO-4.44)",
        )
