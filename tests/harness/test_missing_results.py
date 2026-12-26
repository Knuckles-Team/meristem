"""A result or a record that is missing is named and never empty (MERISTEM-RUN-R041).

One case for each place that once answered with nothing: ``PLACES`` is the list.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from support.scripted_port import ScriptedPort, answer

from meristem.core.alternatives import Ways
from meristem.graph.agent_steps import step_way
from meristem.graph.metrics import RunMetrics
from meristem.graph.state import GraphState
from meristem.harness import designation, program_reuse, run_outcomes, skill_events
from meristem.harness.turn_timing import record_turn_timing
from meristem.host_ports import ToolStepResult
from meristem.runtime import DockerWorkspace, LocalWorkspace
from meristem.runtime.bridge import _CWD_MARKER, ActionDispatcher
from meristem.runtime.workspace import WorkspaceState

SECRET = "a text at a secret place"


def _broken(*_args: Any, **_more: Any) -> Any:
    raise OSError(SECRET)


def _state(ways: Ways) -> GraphState:
    state = GraphState(run_id="r1", query="q")
    state.ways = ways
    return state


async def _usage(ways: Ways) -> None:
    metrics = RunMetrics()
    metrics.bind_usage(_broken, run_id="r1", ways=ways)
    metrics.emit_step_usage(0, None, None, SimpleNamespace(model_name="m"))  # type: ignore[arg-type]


async def _timing(ways: Ways) -> None:
    kept = await record_turn_timing(
        ScriptedPort(),
        run_ref="r1",
        receipt_ref="x",
        request_started_ns=0,
        run_started_ns=0,
        ways=ways,
        clock=_broken,
    )
    assert kept is False


async def _capability(ways: Ways) -> None:
    port = ScriptedPort(capability_outcome=answer(refusal="AWAY"))
    given = designation.Designation(
        tools=("t",), agents=(), skills=(), why={}, record_digest="d"
    )
    [one] = await designation.report_capability_outcomes(_state(ways), port, given, {})
    assert one["refusal_code"] == "AWAY"


async def _reuse(ways: Ways) -> None:
    port = ScriptedPort(RunRecord=answer(refusal="AWAY"))
    outcome = program_reuse.ReuseOutcome("fallback", "sig")
    code = await program_reuse.report_reuse(outcome, _state(ways), port, [].append)
    assert code == "AWAY"


async def _decision(ways: Ways) -> None:
    state = _state(ways)
    state.note_record("k", "d")
    port = ScriptedPort(Evaluate=answer(refusal="AWAY"))
    [one] = await run_outcomes.report_outcomes(state, port)
    assert one["refusal_code"] == "AWAY"


async def _tool(ways: Ways) -> None:
    kept = await run_outcomes.evaluate_tool_outcome(
        ToolStepResult(result=1, routing_record_digest="d"),
        ScriptedPort(Evaluate=answer(refusal="AWAY")),
        run_id="r1",
        task_id="t1",
        ways=ways,
    )
    assert kept is None


async def _skill(ways: Ways) -> None:
    async def away(_method: str, _payload: Any) -> Any:
        raise ConnectionError(SECRET)

    assert not await skill_events.send_engine(away, "SkillTelemetry", {}, ways)


#: Each record or measurement, and the word under which it is counted.
PLACES: dict[str, tuple[Callable[[Ways], Awaitable[None]], str]] = {
    "step_usage": (_usage, "OSError"),
    "turn_timing": (_timing, "OSError"),
    "capability_outcome": (_capability, "AWAY"),
    "program_reuse": (_reuse, "AWAY"),
    "evaluation": (_decision, "AWAY"),
    "SkillTelemetry": (_skill, "ConnectionError"),
}


@pytest.mark.spec("MERISTEM-RUN-R041")
@pytest.mark.parametrize("place", sorted(PLACES))
async def test_a_record_that_is_not_kept_is_counted(place: str) -> None:
    counted: list[Any] = []
    ways = Ways(counted=counted.append)
    lose, code = PLACES[place]
    await lose(ways)
    [one] = counted
    assert (one["type"], one["for"], one["code"]) == ("record_not_kept", place, code)
    assert SECRET not in str(ways.went_without)


@pytest.mark.spec("MERISTEM-RUN-R041")
async def test_the_outcome_of_a_tool_says_when_it_was_not_kept() -> None:
    ways = Ways()
    await _tool(ways)
    assert [one["code"] for one in ways.went_without] == ["AWAY"]


async def _folder(tmp_path: Path) -> None:
    """A folder that could not be read is not the folder of before."""
    backend = LocalWorkspace(root=str(tmp_path))
    state = WorkspaceState(cwd="/before")
    dispatcher = ActionDispatcher()
    assert dispatcher._sync_cwd(backend, state) == ""
    (tmp_path / _CWD_MARKER).mkdir()
    assert dispatcher._sync_cwd(backend, state) == "IsADirectoryError"
    assert state.cwd == "/before"


async def _runtime(_tmp_path: Path) -> None:
    """A runtime that is not there differs from one that does not answer."""
    workspace = DockerWorkspace(run_id="r1")
    try:
        assert not workspace.is_available()
        assert workspace.unusable == {
            "docker": "not installed",
            "podman": "did not answer (OSError)",
        }
    finally:
        workspace.root.exists() and workspace.root.rmdir()


async def _step(_tmp_path: Path) -> None:
    """A step that goes on without an earlier one says which."""
    ways = Ways.of([step_way("c", "a"), step_way("c", "b")])
    ways.take("step.c.b", when="predecessor_ended")
    [one] = ways.went_without
    assert (one["for"], one["loss"]) == ("b", ["complete"])


@pytest.mark.spec("MERISTEM-RUN-R041")
@pytest.mark.parametrize("place", [_folder, _runtime, _step])
async def test_each_place_names_what_it_did_not_read(
    place: Callable[[Path], Awaitable[None]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("shutil.which", lambda name: name if name == "podman" else None)
    monkeypatch.setattr("subprocess.run", _broken)
    await place(tmp_path)
