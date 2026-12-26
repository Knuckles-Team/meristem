"""The bounds of the client tools, and what a model reads when one is met."""

from __future__ import annotations

import math
from dataclasses import dataclass

_BYTES = ("request_bytes", "output_bytes")
_SECONDS = ("timeout_seconds", "command_seconds")


@dataclass(frozen=True)
class ClientToolLimits:
    """Received ceilings; defaults apply only when the host omits limits."""

    request_bytes: int = 65_536
    output_bytes: int = 65_536
    #: How long the client may take for one step. Waiting for a person is no part of it.
    timeout_seconds: float = 30.0
    #: How long one command may run after it was allowed.
    command_seconds: float = 600.0
    #: What stands before the name of a limit in the settings of the host.
    setting_prefix: str = ""

    def __post_init__(self) -> None:
        for name in _BYTES:
            value = getattr(self, name)
            if type(value) is not int or value <= 0:
                raise ValueError("client byte limits must be positive integers")
        for name in _SECONDS:
            value = getattr(self, name)
            if not math.isfinite(value) or value <= 0:
                raise ValueError("client timeout must be finite and positive")

    def setting(self, name: str) -> str:
        """The name under which the operator finds the limit ``name``."""
        return f"{self.setting_prefix}{name}".upper() if self.setting_prefix else name

    def cut(self, text: str) -> str:
        """The start of ``text`` that fits, and a marker that says what is missing."""
        raw = text.encode("utf-8")
        if len(raw) <= self.output_bytes:
            return text
        kept = raw[: self.output_bytes].decode("utf-8", "ignore")
        shown = len(kept.encode("utf-8"))
        return f"{kept}\n[cut: {shown} of {len(raw)} bytes shown; limit {self.setting('output_bytes')}]"
