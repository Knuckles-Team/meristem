"""Another way is taken only when it is declared (MERISTEM-RUN-R040).

The terms are those of the core ontology (``DeclaredAlternative`` and ``Shortcut``). A
declaration names the step, the condition and the loss. A refusal, a change with an unknown
end and a fault without a listed code can not be declared away: :class:`Alternative` refuses
such a declaration, and :meth:`Ways.take` tests the fault again.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import asdict, dataclass, field
from types import MappingProxyType
from typing import Any, NoReturn

from .fault_codes import CONDITION_KINDS, FAULT_KINDS

__all__ = [
    "Alternative",
    "AlternativeNotAllowed",
    "AlternativeNotDeclared",
    "Shortcut",
    "Ways",
    "declaration",
    "kind_of",
]

CONDITIONS = frozenset(
    {
        "not_connected",
        "not_found",
        "unsupported",
        "timed_out",
        "too_old",
        "predecessor_ended",
        "ended_with_fault",
    }
)
LOSSES = frozenset(
    {"complete", "fresh", "exact", "slower", "less_isolated", "no_result", "none"}
)
DECLARERS = frozenset({"product", "operator", "workflow", "plan"})
VALID_WHILE = frozenset({"same_input", "same_source_versions", "not_older_than"})
_CODE = re.compile(r"[A-Z][A-Z0-9_]*")
#: What each condition says to a person.
_REASONS: Mapping[str, str] = MappingProxyType(
    {
        "not_connected": "it is not connected",
        "not_found": "nothing was found",
        "unsupported": "it is not supported here",
        "timed_out": "it did not answer in time",
        "too_old": "it is too old",
        "predecessor_ended": "the step before it ended without a result",
        "ended_with_fault": "it had a fault",
    }
)


class AlternativeNotAllowed(ValueError):
    """The declaration covers what nobody may declare away."""

    code = "ALTERNATIVE_NOT_ALLOWED"


class AlternativeNotDeclared(LookupError):
    """A step named a way that this run does not have."""

    code = "ALTERNATIVE_NOT_DECLARED"


def _allowed(holds: bool, why: str) -> None:
    if not holds:
        raise AlternativeNotAllowed(why)


@dataclass(frozen=True, slots=True)
class Alternative:
    """One declared way that gives the result, or the declared absence of a result."""

    id: str
    #: The step whose result is replaced or missing, and what a person calls it.
    stands_for: str
    label: str
    when: frozenset[str] = frozenset()
    loss: frozenset[str] = frozenset()
    #: The other step, tool or operator; ``None`` when the run goes on without a result.
    use: str | None = None
    #: The fault codes that ``ended_with_fault`` covers.
    covers: frozenset[str] = frozenset()
    effect: str = "read"
    asks_person: bool = False
    order: int = 1
    declared_by: str = "product"
    version: str = "1"

    def __post_init__(self) -> None:
        for name in ("when", "loss", "covers"):
            object.__setattr__(self, name, frozenset(getattr(self, name)))
        named = (self.id, self.stands_for, self.label, self.version)
        _allowed(all(named), "a declaration names its id, step, label and version")
        _allowed(self.when <= CONDITIONS, "a condition is not in the closed list")
        _allowed(bool(self.loss) and self.loss <= LOSSES, "the loss is not listed")
        _allowed(self.loss == {"none"} or "none" not in self.loss, "none stands alone")
        _allowed(self.effect in ("read", "write"), "the effect is read or write")
        _allowed(self.order >= 1, "the order begins at 1")
        _allowed(self.declared_by in DECLARERS, "nobody of the list declared it")
        _allowed(
            "less_isolated" not in self.loss
            or self.declared_by in ("product", "operator"),
            "only the product or an operator takes a loss of isolation",
        )
        _allowed(
            bool(self.covers) == ("ended_with_fault" in self.when),
            "ended_with_fault names each code that it covers, and no other one does",
        )
        _allowed(
            all(_CODE.fullmatch(code) for code in self.covers),
            "a covered fault is one whole code; there is no wildcard",
        )
        _allowed(
            self.effect == "read" or not self.when & {"ended_with_fault", "timed_out"},
            "a change whose end can be unknown has no alternative",
        )
        self._own_rules()

    def _own_rules(self) -> None:
        _allowed(bool(self.when), "an alternative names its condition")
        _allowed(
            self.use is not None or self.loss <= {"no_result", "complete"},
            "without another way the loss is no_result or complete",
        )

    def fields(self) -> dict[str, Any]:
        """The declaration as plain data, so that a restored run keeps its version."""
        said = asdict(self)
        return {
            name: sorted(value) if isinstance(value, frozenset) else value
            for name, value in said.items()
        }


@dataclass(frozen=True, slots=True)
class Shortcut(Alternative):
    """A declared way to leave a step out because a valid result of it is there."""

    skips: tuple[str, ...] = ()
    because: str = ""
    valid_while: frozenset[str] = frozenset()
    valid_for_seconds: int | None = None

    def _own_rules(self) -> None:
        object.__setattr__(self, "valid_while", frozenset(self.valid_while))
        _allowed(bool(self.skips), "a shortcut names each step that it leaves out")
        _allowed(bool(self.because), "a shortcut names the result it relies on")
        _allowed(
            bool(self.valid_while) and self.valid_while <= VALID_WHILE,
            "a shortcut names the rule under which the kept result is valid",
        )
        _allowed(
            "not_older_than" not in self.valid_while
            or (self.valid_for_seconds or 0) > 0,
            "not_older_than names its longest age",
        )


def declaration(said: Mapping[str, Any]) -> Alternative:
    """The declaration that :meth:`Alternative.fields` wrote; judged again."""
    fields: dict[str, Any] = dict(said)
    if "skips" not in fields:
        return Alternative(**fields)
    return Shortcut(**{**fields, "skips": tuple(fields["skips"])})


def _code_of(fault: BaseException) -> str | None:
    code = getattr(fault, "code", None)
    return code.upper() if isinstance(code, str) and code.strip() else None


def kind_of(fault: BaseException, kinds: Mapping[str, str]) -> str | None:
    """The kind of the code that ``fault`` carries, or ``None`` without a listed one."""
    code = _code_of(fault)
    return None if code is None else kinds.get(code)


@dataclass
class Ways:
    """The declarations of one run, and what it went without."""

    declared: Mapping[str, Alternative] = field(default_factory=dict)
    kinds: Mapping[str, str] = field(default_factory=lambda: FAULT_KINDS)
    #: The ids that an operator took back; asked at each use.
    withdrawn: Callable[[], Collection[str]] = tuple
    #: Counts each taken way and each lost record at the host, for its health.
    counted: Callable[[Mapping[str, Any]], None] | None = None
    #: One entry for each way that was taken and each record that was lost.
    went_without: list[dict[str, Any]] = field(default_factory=list)
    #: The events that the run has not sent yet.
    pending: list[dict[str, Any]] = field(default_factory=list)

    @classmethod
    def of(cls, declared: Iterable[Alternative], **more: Any) -> Ways:
        ways: dict[str, Alternative] = {}
        for one in declared:
            if ways.setdefault(one.id, one) != one:
                raise AlternativeNotAllowed("two declarations have one id")
        return cls(declared=ways, **more)

    def _check_codes(self, one: Alternative) -> None:
        for code in sorted(one.covers):
            _allowed(
                self.kinds.get(code) in CONDITION_KINDS,
                f"{code} is not a listed fault, so it can not be covered",
            )

    def check(self) -> None:
        """Refuse a declaration that covers a refusal or a code that nobody listed."""
        for one in self.declared.values():
            self._check_codes(one)

    def take(
        self, way: str, *, when: str | None = None, fault: BaseException | None = None
    ) -> dict[str, Any]:
        """Take the declared way ``way``, or raise the fault that has none.

        Raises:
            AlternativeNotDeclared: the run has no such way, or it was withdrawn.
            BaseException: ``fault`` itself, when the declaration does not cover it.
        """
        one = self.declared.get(way)
        if one is None or way in self.withdrawn():
            self._refuse(fault, AlternativeNotDeclared(way))
        self._check_codes(one)
        code = None if fault is None else _code_of(fault)
        if when is None:
            when = self._condition(fault, one.effect)
        if when not in one.when or (
            when == "ended_with_fault" and code not in one.covers
        ):
            self._refuse(fault, AlternativeNotDeclared(f"{way}: {when or code}"))
        said = f"without {one.label}, because {_REASONS[when]}"
        if one.use is not None:
            said = f"{one.label} came another way, because {_REASONS[when]}"
        taken = {
            "id": one.id,
            "for": one.stands_for,
            "use": one.use,
            "when": when,
            "code": code,
            "loss": sorted(one.loss),
            "version": one.version,
            "said": said,
        }
        self._note("alternative_taken", taken)
        return taken

    def may_leave_out(self, way: str) -> bool:
        """Whether the run has the declared shortcut ``way``, and nobody took it back."""
        one = self.declared.get(way)
        return isinstance(one, Shortcut) and way not in self.withdrawn()

    def left_out(self, way: str) -> None:
        """Name the steps that the shortcut ``way`` left out.

        Raises:
            AlternativeNotDeclared: the run has no such shortcut, or it was withdrawn.
        """
        one = self.declared.get(way)
        if not isinstance(one, Shortcut) or not self.may_leave_out(way):
            raise AlternativeNotDeclared(way)
        entry = {
            "id": one.id,
            "for": one.stands_for,
            "skips": list(one.skips),
            "because": one.because,
            "loss": sorted(one.loss),
            "version": one.version,
            "said": f"{one.label} was left out, because of {one.because}",
        }
        self._note("shortcut_taken", entry, lost=one.loss != {"none"})

    @staticmethod
    def _refuse(fault: BaseException | None, unknown: Exception) -> NoReturn:
        raise fault if fault is not None else unknown

    def _condition(self, fault: BaseException | None, effect: str) -> str | None:
        """The condition that ``fault`` is, or ``None`` when it is none.

        Only the plain time limit counts as one: a run that is out of time carries a type
        of its own, and that is a decision about the run. A change is only known as not
        sent when the connection was refused; one that broke may have carried it.
        """
        if fault is None:
            return None
        if _code_of(fault) is not None:
            fits = kind_of(fault, self.kinds) in CONDITION_KINDS
            return "ended_with_fault" if fits else None
        if type(fault) is TimeoutError:
            return "timed_out"
        lost = ConnectionError if effect == "read" else ConnectionRefusedError
        return "not_connected" if isinstance(fault, lost) else None

    def refused(self, step: str, label: str, code: str) -> dict[str, Any]:
        """Name a part that a missing right kept back; that is an answer, no fault."""
        said = f"without {label}, because you or this agent may not use it"
        entry = {"id": None, "for": step, "when": "refused", "code": code, "said": said}
        self._note("part_refused", entry)
        return entry

    def not_kept(self, what: str, label: str, fault: BaseException | str) -> str:
        """Name a record or a measurement that was not kept; it ends no run (R041).

        Returns the code of the fault, or its type when it has none.
        """
        if isinstance(fault, str):
            code = fault
        else:
            code = str(getattr(fault, "code", None) or type(fault).__name__)
        unclear = isinstance(fault, TimeoutError)
        said = f"{label} was not kept ({code})"
        entry = {"id": None, "for": what, "when": "not_kept", "code": code}
        self._note("record_not_kept", {**entry, "unclear": unclear, "said": said})
        return code

    def _note(self, kind: str, entry: dict[str, Any], *, lost: bool = True) -> None:
        if lost and entry not in self.went_without:
            self.went_without.append(entry)
        self.pending.append({"type": kind, **entry})
        if self.counted is not None:
            self.counted({"type": kind, **entry})
