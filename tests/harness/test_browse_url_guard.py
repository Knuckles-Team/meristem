"""A browse target on a private, loopback or link-local address is refused."""

from __future__ import annotations

import socket

import pytest
from pydantic import ValidationError

from meristem.runtime import browser_tier
from meristem.runtime.browser_tier import _is_private_or_internal
from meristem.runtime.events import BrowseAction

REFUSED = ["http://10.0.0.5/", "http://127.0.0.1/", "http://169.254.0.1/"]
RESOLVES = {"metadata.example": "169.254.0.1", "docs.example": "93.184.215.14"}


def _fake_getaddrinfo(host: str, port: object) -> list[tuple[object, ...]]:
    if host not in RESOLVES:
        raise socket.gaierror("no such host")
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (RESOLVES[host], 0))]


@pytest.mark.spec("MERISTEM-HARNESS-CYCLE-R102")
def test_private_and_metadata_targets_are_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for url in REFUSED:
        with pytest.raises(ValidationError):
            BrowseAction(url=url)
        assert _is_private_or_internal(url) is True
    monkeypatch.setattr(browser_tier.socket, "getaddrinfo", _fake_getaddrinfo)
    assert _is_private_or_internal("http://metadata.example/") is True
    assert _is_private_or_internal("http://unknown.example/") is True
    assert _is_private_or_internal("https://docs.example/") is False
    assert BrowseAction(url="https://docs.example/").url == "https://docs.example/"
