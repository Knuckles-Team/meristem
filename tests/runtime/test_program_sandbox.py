"""Disposable program sandbox (MERISTEM-HARNESS-CYCLE-R103)."""

from __future__ import annotations

import json
import os
import socket
from pathlib import Path

import pytest

from meristem.runtime.program_sandbox import (
    DoorEndpoint,
    ProgramSandbox,
    SandboxLimits,
    SandboxRefusal,
    python_runtime_paths,
)

_LIMITS = SandboxLimits(
    memory_bytes=512 * 1024 * 1024, wall_time_ms=10_000, process_count=8, grace_ms=200
)

_ESCAPE = r"""
import json, os, socket, sys

found = {}
# Reach the os module the way a withdrawn-builtins surface is escaped.
leaked = [c for c in ().__class__.__base__.__subclasses__() if c.__name__ == "_wrap_close"]
host_os = leaked[0].__init__.__globals__["sys"].modules["os"]


def attempt(name, action):
    try:
        action()
    except OSError as exc:
        found[name] = type(exc).__name__
    else:
        found[name] = "reached"


def read(path):
    with open(path, "rb") as handle:
        handle.read(1)


def connect(port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(2)
        sock.connect(("127.0.0.1", port))


def other_socket(family, kind):
    socket.socket(family, kind).close()


attempt("passwd", lambda: read("/etc/passwd"))
attempt("host_environ", lambda: read("/proc/%d/environ" % HOST_PID))
attempt("home", lambda: host_os.listdir(HOME))
attempt("door", lambda: connect(DOOR_PORT))
attempt("other_port", lambda: connect(OTHER_PORT))
attempt("udp", lambda: other_socket(socket.AF_INET, socket.SOCK_DGRAM))
attempt("unix", lambda: other_socket(socket.AF_UNIX, socket.SOCK_STREAM))
attempt("exec_sh", lambda: host_os.execv("/bin/sh", ["/bin/sh", "-c", "true"]))
attempt("fork", host_os.fork)
attempt("signal_host", lambda: host_os.kill(HOST_PID, 0))
attempt("write_outside", lambda: open(OUTSIDE, "w").close())
attempt("write_inside", lambda: open("inside.txt", "w").close())
found["environ"] = dict(host_os.environ)
print(json.dumps(found))
"""


@pytest.mark.spec("MERISTEM-HARNESS-CYCLE-R103")
async def test_program_text_reaches_no_host_file_socket_variable_or_process(
    tmp_path: Path,
):
    door = socket.create_server(("127.0.0.1", 0))
    other = socket.create_server(("127.0.0.1", 0))
    try:
        script = (
            f"HOST_PID = {os.getpid()}\n"
            f"HOME = {str(Path.home())!r}\n"
            f"DOOR_PORT = {door.getsockname()[1]}\n"
            f"OTHER_PORT = {other.getsockname()[1]}\n"
            f"OUTSIDE = {str(tmp_path / 'outside.txt')!r}\n" + _ESCAPE
        )
        sandbox = ProgramSandbox(
            _LIMITS,
            runtime_paths=python_runtime_paths(),
            door=DoorEndpoint("127.0.0.1", door.getsockname()[1]),
            env={"ARBORA_RUN_TOKEN": "run-scoped"},
            work_root=tmp_path,
        )
        outcome = await sandbox.run(script, stdout_max_bytes=65536)
    finally:
        door.close()
        other.close()

    assert (outcome.ending, outcome.exit_code) == ("exited", 0)
    found = json.loads(outcome.stdout)
    environ = found.pop("environ")
    # The interpreter coerces a C locale by itself (PEP 538); that value is
    # set inside the child, never inherited from the host.
    if environ.get("LC_CTYPE") == "C.UTF-8":
        del environ["LC_CTYPE"]
    assert environ == {"ARBORA_RUN_TOKEN": "run-scoped"}
    assert found.pop("door") == "reached"
    assert found.pop("write_inside") == "reached"
    assert all(value != "reached" for value in found.values()), found
    assert not (tmp_path / "outside.txt").exists()


@pytest.mark.spec("MERISTEM-HARNESS-CYCLE-R103")
async def test_memory_and_wall_time_end_distinctly_and_disposal_leaves_nothing(
    tmp_path: Path,
):
    small = SandboxLimits(
        memory_bytes=256 * 1024 * 1024, wall_time_ms=600, process_count=8, grace_ms=100
    )
    endings = []
    for script in ("blob = bytearray(1024 * 1024 * 1024)\n", "while True:\n    pass\n"):
        sandbox = ProgramSandbox(
            small,
            runtime_paths=python_runtime_paths(),
            door=None,
            env={},
            work_root=tmp_path,
        )
        outcome = await sandbox.run(script, stdout_max_bytes=1024)
        endings.append(outcome.ending)
        assert sandbox.pid is not None and sandbox.workdir is not None
        with pytest.raises(ProcessLookupError):
            os.kill(sandbox.pid, 0)
        assert not sandbox.workdir.exists()
    assert endings == ["memory_exceeded", "wall_time_exceeded"]
    assert list(tmp_path.iterdir()) == []


@pytest.mark.spec("MERISTEM-HARNESS-CYCLE-R103")
async def test_a_missing_layer_refuses_before_the_argv_runs(tmp_path: Path):
    marker = tmp_path / "ran"
    sandbox = ProgramSandbox(
        _LIMITS,
        runtime_paths=(),
        door=None,
        env={},
        work_root=tmp_path,
        probe=lambda: ("landlock",),
    )
    with pytest.raises(SandboxRefusal) as refused:
        await sandbox.run(f"open({str(marker)!r}, 'w').close()\n", stdout_max_bytes=16)
    assert (refused.value.code, refused.value.layers) == (
        "SANDBOX_CAPABILITY_MISSING",
        ("landlock",),
    )
    assert sandbox.pid is None and not marker.exists()

    empty = ProgramSandbox(_LIMITS, runtime_paths=(), door=None, env={}, probe=tuple)
    with pytest.raises(SandboxRefusal) as invalid:
        await empty.run("   ", stdout_max_bytes=16)
    assert invalid.value.code == "SANDBOX_ARGV_INVALID"
    missing = ProgramSandbox(
        _LIMITS,
        runtime_paths=(tmp_path / "absent",),
        door=None,
        env={},
        probe=tuple,
    )
    with pytest.raises(SandboxRefusal) as absent:
        await missing.run("pass\n", stdout_max_bytes=16)
    assert absent.value.code == "SANDBOX_ARGV_INVALID"
