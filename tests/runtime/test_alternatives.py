"""Another way is taken only when it is declared (MERISTEM-RUN-R040 to R040.2)."""

from __future__ import annotations

import ast
import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
from pydantic_ai.messages import ModelResponse, TextPart
from pydantic_ai.models.function import FunctionModel

from meristem.core.alternatives import (
    Alternative,
    AlternativeNotAllowed,
    AlternativeNotDeclared,
    Shortcut,
    Ways,
    declaration,
)
from meristem.core.fault_codes import CONDITION_KINDS, FAULT_KINDS, KINDS
from meristem.graph import RunRequest, run
from meristem.graph.checkpoint import CheckpointUnavailable, RunCheckpoint
from meristem.graph.own_settings import own_plan
from meristem.graph.run_clock import RunOverdue
from meristem.graph.state import GraphState, RunStatus
from meristem.host_ports import HostPorts, PartUnavailable

PACKAGE = Path(__file__).parents[2] / "meristem"


class Coded(RuntimeError):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__("a text with a secret")


def way(**more: Any) -> Alternative:
    fields: dict[str, Any] = {
        "id": "w",
        "stands_for": "store",
        "label": "the store",
        "when": {"not_connected", "timed_out", "ended_with_fault"},
        "covers": {"PART_UNAVAILABLE"},
        "loss": {"complete"},
        **more,
    }
    return Alternative(**fields)


@pytest.mark.spec("MERISTEM-RUN-R040")
def test_a_way_that_is_not_declared_is_not_taken() -> None:
    ways = Ways.of([way()])
    fault = ConnectionError("away")
    with pytest.raises(ConnectionError) as same:
        ways.take("other", fault=fault)
    assert same.value is fault
    with pytest.raises(AlternativeNotDeclared):
        ways.take("other", when="not_connected")
    with pytest.raises(AlternativeNotDeclared):
        ways.take("w", when="too_old")
    assert ways.went_without == ways.pending == []
    assert ways.take("w", fault=fault)["when"] == "not_connected"
    assert ways.take("w", fault=TimeoutError())["when"] == "timed_out"


@pytest.mark.spec("MERISTEM-RUN-R040")
def test_two_declarations_with_one_id_are_refused() -> None:
    with pytest.raises(AlternativeNotAllowed):
        Ways.of([way(), way(version="2")])


def _checkpoint(*declared: Alternative) -> RunCheckpoint:
    class Port:
        admission_identity = "admitted-work-item/r1"

        def __init__(self) -> None:
            self.saved: str | None = None

        async def restore(self) -> str | None:
            return self.saved

        async def save(self, content: str) -> None:
            self.saved = content

    state = GraphState(run_id="r1", query="q")
    state.status = RunStatus.RUNNING
    state.outputs = ["a"]
    state.ways = Ways.of(declared)
    plan = own_plan(model="m", steps=("q",))
    checkpoint = RunCheckpoint(Port(), state, plan)  # type: ignore[arg-type]
    checkpoint.history = [ModelResponse(parts=[TextPart("a")])]
    return checkpoint


async def _restored(first: RunCheckpoint, *declared: Alternative) -> Ways:
    await first.save("completed")
    again = _checkpoint(*declared)
    again.port = first.port
    await again.restore()
    return again.state.ways


@pytest.mark.spec("MERISTEM-RUN-R040")
async def test_a_run_keeps_the_version_it_started_with() -> None:
    first = _checkpoint(way(version="1"))
    first.state.ways.take("w", when="not_connected")
    ways = await _restored(first, way(version="2", loss={"fresh"}, use="copy"))
    assert ways.went_without == first.state.ways.went_without
    taken = ways.take("w", when="timed_out")
    assert (taken["version"], taken["loss"], taken["use"]) == ("1", ["complete"], None)


@pytest.mark.spec("MERISTEM-RUN-R040")
async def test_a_withdrawn_alternative_is_not_taken() -> None:
    gone: set[str] = set()
    ways = Ways.of([way()], withdrawn=lambda: gone)
    ways.take("w", when="not_connected")
    gone.add("w")
    with pytest.raises(AlternativeNotDeclared):
        ways.take("w", when="not_connected")
    # A declaration that is gone when the run is restored counts as withdrawn.
    restored = await _restored(_checkpoint(way()))
    with pytest.raises(AlternativeNotDeclared):
        restored.take("w", when="not_connected")


@pytest.mark.spec("MERISTEM-RUN-R040.1")
async def test_a_stored_declaration_is_judged_again() -> None:
    first = _checkpoint(way())
    await first.save("completed")
    port: Any = first.port
    stored = json.loads(port.saved)
    text = json.dumps(stored).replace('"not_connected"', '"refused_by_a_right"')
    port.saved = text
    again = _checkpoint(way())
    again.port = port
    with pytest.raises(CheckpointUnavailable):
        await again.restore()


@pytest.mark.spec("MERISTEM-RUN-R040.1")
@pytest.mark.parametrize(
    "wrong",
    [
        {"id": ""},
        {"version": ""},
        {"when": set()},
        {"when": {"denied"}, "covers": set()},
        {"loss": set()},
        {"loss": {"money"}},
        {"loss": {"none", "fresh"}},
        {"loss": {"fresh"}},
        {"order": 0},
        {"declared_by": "agent"},
        {"declared_by": "person"},
        {"covers": set()},
        {"covers": {"*"}},
        {"covers": {"PART_*"}},
        {"when": {"not_connected"}},
        {"effect": "write", "use": "copy"},
        {"effect": "write", "use": "copy", "when": {"timed_out"}, "covers": set()},
        {"use": "host", "loss": {"less_isolated"}, "declared_by": "workflow"},
        {"use": "host", "loss": {"less_isolated"}, "declared_by": "plan"},
    ],
)
def test_the_shape_refuses_each_wrong_declaration(wrong: dict[str, Any]) -> None:
    with pytest.raises(AlternativeNotAllowed):
        way(**wrong)


@pytest.mark.spec("MERISTEM-RUN-R040.1")
@pytest.mark.parametrize(
    "wrong",
    [
        {"skips": ()},
        {"because": ""},
        {"valid_while": set()},
        {"valid_while": {"always"}},
        {"valid_while": {"not_older_than"}},
    ],
)
def test_a_shortcut_names_what_it_leaves_out_and_why(wrong: dict[str, Any]) -> None:
    fields: dict[str, Any] = {
        "id": "s",
        "stands_for": "plan",
        "label": "the planning",
        "loss": {"none"},
        "skips": ("plan",),
        "because": "stored program",
        "valid_while": {"same_input"},
    }
    kept = Shortcut(**fields)
    assert declaration(json.loads(json.dumps(kept.fields()))) == kept
    with pytest.raises(AlternativeNotAllowed):
        Shortcut(**{**fields, **wrong})


@pytest.mark.spec("MERISTEM-RUN-R040.1")
@pytest.mark.parametrize("kind", sorted(KINDS - CONDITION_KINDS))
def test_no_refusal_by_a_decision_is_a_condition(kind: str) -> None:
    kinds = {**FAULT_KINDS, "HOST_CODE": kind}
    ways = Ways.of([way(covers={"HOST_CODE"})], kinds=kinds)
    with pytest.raises(AlternativeNotAllowed):
        ways.check()
    with pytest.raises(AlternativeNotAllowed):
        ways.take("w", fault=Coded("HOST_CODE"))
    # A code of that kind passes no declaration that covers another code either.
    fault = Coded("HOST_CODE")
    with pytest.raises(Coded) as same:
        Ways.of([way()], kinds=kinds).take("w", fault=fault)
    assert same.value is fault


@pytest.mark.spec("MERISTEM-RUN-R040.1")
async def test_a_host_declaration_over_a_refusal_ends_the_run_at_its_start() -> None:
    class Host:
        def declared(self) -> list[Alternative]:
            return [way(covers={"HOST_DENIED"})]

        def withdrawn(self) -> tuple[str, ...]:
            return ()

        def fault_kinds(self) -> Mapping[str, str]:
            return {"HOST_DENIED": "right"}

        def counted(self, entry: Mapping[str, Any]) -> None: ...

    asked: list[int] = []

    def model(messages: Any, info: Any) -> ModelResponse:
        asked.append(1)
        return ModelResponse(parts=[TextPart("done")])

    plan = own_plan(model=FunctionModel(model), steps=("q",))
    result = await run(
        RunRequest(task="q", ports=HostPorts(alternatives=Host())), plan=plan
    )
    assert (result.status.value, asked) == ("failed", [])
    assert "HOST_DENIED" in str(result.error)


@pytest.mark.spec("MERISTEM-RUN-R040.1")
@pytest.mark.parametrize(
    "fault", [OSError("disk"), KeyError("k"), Coded("NOBODY_LISTED_IT"), RunOverdue()]
)
def test_a_fault_without_a_code_ends_the_step(fault: BaseException) -> None:
    ways = Ways.of([way()])
    with pytest.raises(type(fault)) as same:
        ways.take("w", fault=fault)
    assert same.value is fault and ways.went_without == []


@pytest.mark.spec("MERISTEM-RUN-R040.1")
@pytest.mark.parametrize(
    "fault", [TimeoutError(), ConnectionResetError(), PartUnavailable("X")]
)
def test_a_change_with_an_unknown_end_has_no_alternative(fault: BaseException) -> None:
    write = way(effect="write", use="copy", when={"not_connected"}, covers=())
    ways = Ways.of([write])
    with pytest.raises(type(fault)):
        ways.take("w", fault=fault)
    # Only a refused connection is known not to have carried the change.
    assert ways.take("w", fault=ConnectionRefusedError())["use"] == "copy"


CALLS = re.compile(
    r"(Refus|Unavail|Error|Failed|Rejected|Failure|Stopp|Overdue|Spent|refus|Abstain)"
)
CODE_WORDS = ("code", "refusal_code", "error_code", "reason_code")
CODE = re.compile(r"[A-Za-z][A-Za-z0-9]*(_[A-Za-z0-9]+)+")


def _codes_of_the_source() -> set[str]:
    """Each literal that a refusal is made with or that a name for a code holds."""
    found: set[str] = set()

    def add(value: ast.AST | None) -> None:
        if isinstance(value, ast.Constant) and isinstance(value.value, str):
            if CODE.fullmatch(value.value):
                found.add(value.value.upper())

    for path in PACKAGE.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call):
                name = getattr(node.func, "id", getattr(node.func, "attr", ""))
                if CALLS.search(name):
                    for first in node.args[:1]:
                        add(first)
                    for word in node.keywords:
                        if word.arg in CODE_WORDS:
                            add(word.value)
            elif isinstance(node, (ast.Assign, ast.AnnAssign)):
                targets = (
                    node.targets if isinstance(node, ast.Assign) else [node.target]
                )
                value = getattr(node.value, "value", None)
                for target in targets:
                    name = getattr(target, "id", getattr(target, "attr", ""))
                    if name.lower().endswith("code") or name == value:
                        add(node.value)
    return found


@pytest.mark.spec("MERISTEM-RUN-R040.1")
def test_the_list_of_codes_is_equal_to_the_source() -> None:
    assert _codes_of_the_source() == set(FAULT_KINDS)
    assert set(FAULT_KINDS.values()) <= KINDS


@pytest.mark.spec("MERISTEM-RUN-R040.2")
def test_each_taken_alternative_is_counted() -> None:
    counted: list[Mapping[str, Any]] = []
    ways = Ways.of([way()], counted=counted.append)
    for _ in range(3):
        ways.take("w", fault=PartUnavailable("STORE_AWAY"))
    ways.not_kept("usage", "the usage", Coded("X"))
    # Each one is counted and is an event; the result names a loss once.
    assert [one["type"] for one in counted] == [
        *["alternative_taken"] * 3,
        "record_not_kept",
    ]
    assert len(ways.pending) == 4 and len(ways.went_without) == 2


@pytest.mark.spec("MERISTEM-RUN-R040.2")
async def test_the_result_and_the_model_name_the_loss() -> None:
    async def away(_request: Any) -> Any:
        raise PartUnavailable("STORE_AWAY")

    async def brief(_request: Any) -> Any:
        return None

    told: list[str] = []

    def model(messages: Any, info: Any) -> ModelResponse:
        told.append(str(messages))
        return ModelResponse(parts=[TextPart("done")])

    result = await run(
        RunRequest(
            task="q", ports=HostPorts(ecosystem_look=away, ecosystem_brief=brief)
        ),
        plan=own_plan(model=FunctionModel(model), steps=("q",)),
    )
    assert "failed: STORE_AWAY" in told[0]
    lost = {one["for"]: one for one in result.as_dict()["went_without"]}
    assert set(lost) == {"ecosystem_look", "run_memory"}
    assert lost["run_memory"]["said"].endswith("because it is not connected")
    assert lost["ecosystem_look"]["code"] == "PART_UNAVAILABLE"
    assert lost["ecosystem_look"]["loss"] == ["complete"]


@pytest.mark.spec("MERISTEM-RUN-R040.2")
async def test_a_result_without_a_loss_has_no_list() -> None:
    def model(messages: Any, info: Any) -> ModelResponse:
        return ModelResponse(parts=[TextPart("done")])

    plan = own_plan(model=FunctionModel(model), steps=("q",))
    result = await run(RunRequest(task="q", ports=HostPorts()), plan=plan)
    assert "went_without" not in result.as_dict()
