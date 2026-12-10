"""Code step (MERISTEM-HARNESS-CYCLE-R097)."""

from __future__ import annotations

from pathlib import Path

import pytest

from meristem.harness.plan_runtime import run_code_step
from meristem.runtime.program_sandbox import (
    ProgramSandbox,
    SandboxLimits,
    python_runtime_paths,
)

_LIMITS = SandboxLimits(
    memory_bytes=512 * 1024 * 1024, wall_time_ms=10_000, process_count=8, grace_ms=200
)


def _sandbox(work_root: Path) -> ProgramSandbox:
    return ProgramSandbox(
        _LIMITS,
        runtime_paths=python_runtime_paths(),
        door_socket=None,
        env={},
        work_root=work_root,
    )


@pytest.mark.spec("MERISTEM-HARNESS-CYCLE-R097")
async def test_only_the_return_value_reaches_context_and_large_return_fails(
    tmp_path: Path,
):
    script = "import sys\nprint('intermediate', file=sys.stderr)\nprint('done')\n"
    step = {"mode": "code", "script": script}
    result = await run_code_step(step, _sandbox(tmp_path))
    assert (result.status, result.value, result.code) == ("completed", "done\n", None)

    big = {"mode": "code", "script": "print('x' * 100, end='')\n"}
    failed = await run_code_step(big, _sandbox(tmp_path), return_max_bytes=50)
    assert (failed.status, failed.code, failed.value) == (
        "failed",
        "CODE_STEP_RETURN_TOO_LARGE",
        "",
    )

    crashed = await run_code_step(
        {"mode": "code", "script": "raise SystemExit(3)\n"}, _sandbox(tmp_path)
    )
    assert (crashed.status, crashed.code, crashed.value) == ("failed", "exited", "")
    assert list(tmp_path.iterdir()) == []
