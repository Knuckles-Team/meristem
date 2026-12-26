"""What one program of a run may use, and what stays outside (MERISTEM-RUN-R037.4)."""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType

__all__ = ["OUTSIDE_PROGRAM", "PROGRAM_TOOL", "ProgramBounds"]

PROGRAM_TOOL = "run_code"
#: The mark in the metadata of a tool that steers the run itself: it stays outside.
OUTSIDE_PROGRAM = MappingProxyType({"outside_program": True})


@dataclass(frozen=True, slots=True, kw_only=True)
class ProgramBounds:
    """What one program may use. The host writes each bound; none has a value here."""

    #: Time of work; waiting for a tool or a person does not count.
    seconds: float
    memory_bytes: int
    #: Calls of tools in one program, and how many of them may change something before a
    #: person is asked for more.
    calls: int
    changes: int
    #: The same for all programs of the run and of everything that it started. The host
    #: takes them from its capacity. At one of them the run goes on with what it has.
    run_reads: int
    run_changes: int
    printed_chars: int
    #: Programs with a fault, one after the other, before the run ends.
    faults: int
    #: Layers of the worker that the host demands; a run without one does not start.
    layers: tuple[str, ...]
