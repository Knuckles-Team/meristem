"""The worker of a program reaches nothing but the harness (MERISTEM-RUN-R037.1)."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import program_support
import pytest
from pydantic_ai.messages import ModelResponse, TextPart
from pydantic_ai.models.function import FunctionModel
from pydantic_ai.toolsets import FunctionToolset

from meristem.core import program_worker
from meristem.graph.executor import run
from meristem.graph.state import HarnessConfig, RunPlan, RunRequest, RunStatus
from meristem.harness.program_bounds import ProgramBounds

pytestmark = pytest.mark.spec("MERISTEM-RUN-R037.1")
linux = sys.platform.startswith("linux")


async def _run(called: list[str], **bounds: Any) -> tuple[Any, int]:
    """A run whose model calls ``touch`` once; the result, and how often it was asked."""
    asked = 0

    def touch() -> str:
        called.append("touch")
        return "touched"

    def model(_messages: Any, _info: Any) -> ModelResponse:
        nonlocal asked
        asked += 1
        part = program_support.call("touch") if asked == 1 else TextPart("done")
        return ModelResponse(parts=[part])

    plan = RunPlan(
        model=FunctionModel(model),
        steps=("go",),
        toolsets=(FunctionToolset([touch]),),
        harness=HarnessConfig(program=ProgramBounds(**bounds)),
    )
    return await run(RunRequest(task="go"), plan=plan), asked


def test_code_in_the_place_of_the_interpreter_reaches_nothing(tmp_path: Path) -> None:
    if not linux:
        # Said openly in the documentation: there is no filter on this system.
        assert set(program_worker.missing_layers()) == set(program_worker.LAYERS)
        return
    victim = tmp_path / "victim"
    victim.write_text("as before")
    before = victim.stat().st_mode
    attack = Path(__file__).with_name("program_attack.py")
    worker = subprocess.Popen(
        [sys.executable, str(attack), str(victim), str(os.getpid())],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env={},
    )
    assert worker.stdout is not None
    first = worker.stdout.readline()
    if first != b"ready\n":
        pytest.fail(worker.communicate()[1].decode())
    program_worker.seal(worker.pid)
    out, err = worker.communicate(b"!", timeout=20)
    told = json.loads(out or b"{}")
    assert told["possible"] == [], err.decode()
    assert told["tried"] == 42 and "filter" not in told["missing"]
    assert (victim.read_text(), victim.stat().st_mode) == ("as before", before)
    assert list(tmp_path.iterdir()) == [victim]


def _answer(steps: list[tuple[int, int, int, int]], call: dict[int, int]) -> int:
    """What the kernel answers by ``steps`` to a call, given as its words by their place."""
    at, held = 0, 0
    while True:
        kind, met, unmet, value = steps[at]
        at += 1
        if kind == program_worker._RETURN:
            return value
        if kind == program_worker._LOAD:
            held = call.get(value, 0)
            continue
        holds = {
            program_worker._EQUAL: held == value,
            program_worker._FLOOR: held >= value,
            program_worker._ANY_BIT: bool(held & value),
        }[kind]
        at += met if holds else unmet


@pytest.mark.parametrize("machine", ["x86_64", "aarch64"])
def test_the_filter_admits_a_list_and_refuses_the_rest(machine: str) -> None:
    column, architecture = program_worker._ARCHITECTURES[machine]
    pid, address = 77, 0x123456789012
    steps = program_worker.filter_program(machine, pid, address)

    def judged(number: int, *values: int, of: int = architecture) -> int:
        call = {0: number, 4: of}
        for place, value in enumerate(values):
            call[16 + 8 * place] = value & 0xFFFFFFFF
            call[20 + 8 * place] = value >> 32
        return _answer(steps, call)

    listed = {numbers[column] for numbers in program_worker._CALLS.values()} - {None}
    some = {number[column] for number, _, _ in program_worker._ONLY_WITH.values()}
    some |= {number[column] for number, _ in program_worker._OPEN} - {None}
    some |= {program_worker._EXECVE[column], program_worker._CLONE[column]}
    assert not listed & some
    admitted = {n for n in range(600) if judged(n) == program_worker._ALLOW}
    # Without an argument that is right, only the list, and opening a file to read it.
    assert listed <= admitted <= listed | some
    start, clone = program_worker._EXECVE[column], program_worker._CLONE[column]
    assert judged(start, address) == program_worker._ALLOW
    for wrong in (address + 1, address + (1 << 32), address & 0xFFFFFFFF, 0):
        assert judged(start, wrong) == program_worker._REFUSE
    assert judged(clone, 0x10000) == program_worker._ALLOW
    assert judged(clone, 17) == program_worker._REFUSE
    kill = program_worker._ONLY_WITH["kill"][0][column]
    assert [judged(kill, who) for who in (pid, pid + 1)] == [
        program_worker._ALLOW,
        program_worker._REFUSE,
    ]
    other = next(
        a for m, (_, a) in program_worker._ARCHITECTURES.items() if m != machine
    )
    assert judged(0, of=other) == program_worker._KILL


def _lives(pid: int) -> bool:
    """Whether the process still runs; one that ended may wait for its parent."""
    try:
        os.kill(pid, 0)
        state = Path(f"/proc/{pid}/stat").read_text() if linux else ""
    except (ProcessLookupError, FileNotFoundError):
        return False
    return not state.rpartition(")")[2].startswith(" Z")


async def test_no_program_goes_in_when_the_worker_can_not_be_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pids: list[int] = []

    def fails(pid: int | None) -> None:
        assert pid is not None
        pids.append(pid)
        raise OSError("the kernel says no")

    monkeypatch.setattr(program_worker, "seal", fails)
    called: list[str] = []
    result, asked = await _run(called)
    assert (result.status, called, asked) == (RunStatus.FAILED, [], 1)
    assert "the kernel says no" in str(result.error)
    assert pids
    async with asyncio.timeout(10):
        while any(map(_lives, pids)):
            await asyncio.sleep(0.01)


def _launcher(folder: Path, text: str) -> str:
    path = folder / "launcher"
    path.write_text(f"#!{sys.executable}\n{text}")
    path.chmod(0o700)
    return str(path)


def test_the_probe_names_a_missing_layer(tmp_path: Path) -> None:
    if not linux:
        assert set(program_worker.missing_layers()) == set(program_worker.LAYERS)
        return
    assert "filter" not in program_worker.missing_layers()
    without = _launcher(
        tmp_path,
        "from meristem.core import program_worker as worker\n"
        "def none(*_): raise OSError('this kernel has no rule')\n"
        "worker._install_files = none\n"
        "worker.main()\n",
    )
    missing = program_worker.missing_layers(without)
    assert missing["files"] == "this kernel has no rule" and "filter" not in missing
    broken = _launcher(tmp_path, "import sys; sys.exit('filter: refused here')\n")
    assert program_worker.missing_layers(broken) == dict.fromkeys(
        program_worker.LAYERS, "filter: refused here"
    )


@pytest.mark.parametrize(
    ("missing", "demanded", "runs"),
    [
        ({}, ("files", "namespaces"), True),
        ({"namespaces": "the host says no"}, (), True),
        ({"namespaces": "the host says no"}, ("namespaces",), False),
        ({"filter": "the host says no"}, (), not linux),
    ],
)
async def test_a_demanded_layer_that_is_missing_refuses(
    monkeypatch: pytest.MonkeyPatch,
    missing: dict[str, str],
    demanded: tuple[str, ...],
    runs: bool,
) -> None:
    monkeypatch.setattr(program_worker, "missing_layers", lambda: missing)
    called: list[str] = []
    result, asked = await _run(called, layers=demanded)
    if runs:
        assert (result.status, called) == (RunStatus.COMPLETED, ["touch"])
        return
    assert (result.status, called, asked) == (RunStatus.FAILED, [], 0)
    assert "PROGRAM_TOOL_UNAVAILABLE" in str(result.error)
    assert "the host says no" in str(result.error)
