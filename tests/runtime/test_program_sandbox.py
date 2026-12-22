"""Disposable program sandbox (MERISTEM-HARNESS-CYCLE-R103)."""

from __future__ import annotations

import asyncio
import functools
import json
import os
import socket
import struct
import sys
from pathlib import Path

import pytest

from meristem.runtime.program_sandbox import (
    DOOR_SOCKET_ENV,
    ProgramSandbox,
    SandboxLimits,
    SandboxRefusal,
    probe_layers,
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


def door():
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.connect(os.environ["ARBORA_DOOR_SOCKET"])
        sock.sendall(b"ping")
        if sock.recv(4) != b"pong":
            raise OSError("no answer")


def other_socket(family, kind):
    socket.socket(family, kind).close()


attempt("passwd", lambda: read("/etc/passwd"))
attempt("host_environ", lambda: read("/proc/%d/environ" % HOST_PID))
attempt("home", lambda: host_os.listdir(HOME))
attempt("door", door)
attempt("other_port", lambda: connect(OTHER_PORT))
attempt("udp", lambda: other_socket(socket.AF_INET, socket.SOCK_DGRAM))
attempt("netlink", lambda: other_socket(socket.AF_NETLINK, socket.SOCK_RAW))
attempt("exec_sh", lambda: host_os.execv("/bin/sh", ["/bin/sh", "-c", "true"]))
attempt("fork", host_os.fork)
attempt("signal_host", lambda: host_os.kill(HOST_PID, 0))
attempt("write_outside", lambda: open(OUTSIDE, "w").close())
attempt("write_inside", lambda: open("inside.txt", "w").close())
found["environ"] = dict(host_os.environ)
print(json.dumps(found))
"""


class _Door:
    """A host Unix socket that answers ``pong`` and notes each caller's netns."""

    def __init__(self) -> None:
        self.caller_netns: list[str] = []

    async def __call__(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        sock = writer.get_extra_info("socket")
        creds = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
        pid = struct.unpack("3i", creds)[0]
        self.caller_netns.append(os.readlink(f"/proc/{pid}/ns/net"))
        await reader.readexactly(4)
        writer.write(b"pong")
        await writer.drain()
        writer.close()


def _sandbox(tmp_path: Path, door_socket: Path | None, **extra) -> ProgramSandbox:
    return ProgramSandbox(
        _LIMITS,
        runtime_paths=python_runtime_paths(),
        door_socket=door_socket,
        env={"ARBORA_RUN_TOKEN": "run-scoped"},
        work_root=tmp_path,
        **extra,
    )


@pytest.mark.spec("MERISTEM-HARNESS-CYCLE-R103")
async def test_program_text_reaches_no_host_file_socket_variable_or_process(
    tmp_path: Path,
):
    door_path = tmp_path / "door.sock"
    server = await asyncio.start_unix_server(_Door(), str(door_path))
    other = socket.create_server(("127.0.0.1", 0))
    try:
        script = (
            f"HOST_PID = {os.getpid()}\n"
            f"HOME = {str(Path.home())!r}\n"
            f"OTHER_PORT = {other.getsockname()[1]}\n"
            f"OUTSIDE = {str(tmp_path / 'outside.txt')!r}\n" + _ESCAPE
        )
        sandbox = _sandbox(tmp_path, door_path)
        outcome = await sandbox.run(script, stdout_max_bytes=65536)
    finally:
        server.close()
        other.close()

    assert (outcome.ending, outcome.exit_code) == ("exited", 0)
    found = json.loads(outcome.stdout)
    environ = found.pop("environ")
    # The interpreter coerces a C locale by itself (PEP 538); that value is
    # set inside the child, never inherited from the host.
    if environ.get("LC_CTYPE") == "C.UTF-8":
        del environ["LC_CTYPE"]
    assert environ == {
        "ARBORA_RUN_TOKEN": "run-scoped",
        DOOR_SOCKET_ENV: "/run/door.sock",
        "PWD": str(sandbox.workdir),
    }
    assert found.pop("door") == "reached"
    assert found.pop("write_inside") == "reached"
    assert all(value != "reached" for value in found.values()), found
    assert not (tmp_path / "outside.txt").exists()


_NETWORK = r"""
import json, os, socket

found = {}


def attempt(name, action):
    try:
        action()
    except OSError as exc:
        found[name] = type(exc).__name__
    else:
        found[name] = "reached"


def tcp(address):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(2)
        sock.connect(address)


def unix(path):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.connect(path)
        sock.sendall(b"ping")
        return sock.recv(4).decode()


attempt("external_tcp", lambda: tcp(("192.0.2.1", 80)))
attempt("host_loopback_tcp", lambda: tcp(("127.0.0.1", LOOPBACK_PORT)))
attempt("other_host_socket", lambda: unix(OTHER_SOCKET))
found["door"] = unix(os.environ["ARBORA_DOOR_SOCKET"])
print(json.dumps(found))
"""


@pytest.mark.spec("MERISTEM-HARNESS-CYCLE-R103")
async def test_outbound_tcp_fails_and_only_the_bind_mounted_door_socket_answers(
    tmp_path: Path,
):
    door, other = _Door(), _Door()
    door_path, other_path = tmp_path / "door.sock", tmp_path / "other.sock"
    door_server = await asyncio.start_unix_server(door, str(door_path))
    other_server = await asyncio.start_unix_server(other, str(other_path))
    loopback = socket.create_server(("127.0.0.1", 0))
    try:
        script = (
            f"LOOPBACK_PORT = {loopback.getsockname()[1]}\n"
            f"OTHER_SOCKET = {str(other_path)!r}\n" + _NETWORK
        )
        outcome = await _sandbox(tmp_path, door_path).run(
            script, stdout_max_bytes=65536
        )
    finally:
        door_server.close()
        other_server.close()
        loopback.close()

    assert (outcome.ending, outcome.exit_code) == ("exited", 0)
    found = json.loads(outcome.stdout)
    assert found.pop("door") == "pong"
    assert found == {
        "external_tcp": "PermissionError",
        "host_loopback_tcp": "PermissionError",
        "other_host_socket": "FileNotFoundError",
    }
    assert other.caller_netns == []
    # The caller on the door socket sits in its own network namespace.
    assert door.caller_netns and door.caller_netns[0] != os.readlink(
        "/proc/self/ns/net"
    )


# Stand-in launchers: one that fails, one that runs the child in the launching
# namespace (as a container without user namespaces would), one that hangs.
_FAILING = "raise SystemExit(1)\n"
_SHARED = "argv = sys.argv[sys.argv.index('--') + 1 :]\nos.execv(argv[0], argv)\n"
_HANGING = "read, _ = os.pipe()\nos.read(read, 1)\n"


def _launcher(tmp_path: Path, name: str, body: str) -> Path:
    """A stand-in namespace launcher written in Python, no host program."""
    path = tmp_path / name
    path.write_text(f"#!{sys.executable} -I\nimport os, sys\n{body}")
    path.chmod(0o700)
    return path


@pytest.mark.spec("MERISTEM-HARNESS-CYCLE-R103")
async def test_without_its_own_network_namespace_the_run_refuses_before_the_script(
    tmp_path: Path,
):
    work = tmp_path / "work"
    work.mkdir()
    failing = _launcher(tmp_path, "failing", _FAILING)
    # The child's own check must refuse a launcher that skips the namespace.
    shared = _launcher(tmp_path, "shared", _SHARED)
    for tool in (tmp_path / "absent", failing, shared):
        marker = tmp_path / "ran"
        sandbox = _sandbox(work, None, probe=tuple, namespace_tool=tool)
        with pytest.raises(SandboxRefusal) as refused:
            await sandbox.run(
                f"open({str(marker)!r}, 'w').close()\n", stdout_max_bytes=16
            )
        assert (refused.value.code, refused.value.layers) == (
            "SANDBOX_CAPABILITY_MISSING",
            ("netns",),
        ), tool
        assert not marker.exists()
    assert list(work.iterdir()) == []


@pytest.mark.spec("MERISTEM-HARNESS-CYCLE-R103")
def test_the_probe_names_netns_unless_a_trial_child_gets_its_own_namespace(
    tmp_path: Path,
):
    work = tmp_path / "work"
    work.mkdir()
    stand_ins = [tmp_path / "absent"] + [
        _launcher(tmp_path, name, body)
        for name, body in (
            ("failing", _FAILING),
            ("shared", _SHARED),
            ("hanging", _HANGING),
        )
    ]
    for tool in stand_ins:
        assert probe_layers(tool, deadline_s=0.3, work_root=work) == ("netns",), tool
    assert probe_layers(deadline_s=5.0, work_root=work) == ()
    assert list(work.iterdir()) == []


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
            door_socket=None,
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
        door_socket=None,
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

    empty = ProgramSandbox(
        _LIMITS, runtime_paths=(), door_socket=None, env={}, probe=tuple
    )
    with pytest.raises(SandboxRefusal) as invalid:
        await empty.run("   ", stdout_max_bytes=16)
    assert invalid.value.code == "SANDBOX_ARGV_INVALID"
    missing = ProgramSandbox(
        _LIMITS,
        runtime_paths=(tmp_path / "absent",),
        door_socket=None,
        env={},
        probe=tuple,
    )
    with pytest.raises(SandboxRefusal) as absent:
        await missing.run("pass\n", stdout_max_bytes=16)
    assert absent.value.code == "SANDBOX_ARGV_INVALID"


_RANDOM = r"""
import os

drawn = os.urandom(32)
with open("/dev/urandom", "rb") as device:
    read = device.read(32)
try:
    open("/dev/urandom", "wb").close()
except OSError as exc:
    write = type(exc).__name__
else:
    write = "reached"
print(len(drawn), len(read), len(set(drawn + read)) > 1, write)
"""


@pytest.mark.spec("MERISTEM-HARNESS-CYCLE-R103")
async def test_the_started_sandbox_draws_random_bytes(tmp_path: Path):
    outcome = await _sandbox(tmp_path, None).run(_RANDOM, stdout_max_bytes=1024)

    assert (outcome.ending, outcome.exit_code) == ("exited", 0)
    assert outcome.stdout == b"32 32 True PermissionError\n"
    assert probe_layers(work_root=tmp_path) == ()


@pytest.mark.spec("MERISTEM-HARNESS-CYCLE-R103")
async def test_nothing_of_dev_but_the_random_device_is_in_view(tmp_path: Path):
    names = sorted(os.listdir("/dev"))
    assert {"null", "zero", "urandom"} <= set(names)
    # ``stat`` sees the mount view itself; Landlock does not restrict it.
    script = (
        "import json, os\n"
        f"names = {[*names, 'random', 'shm', 'pts']!r}\n"
        "print(json.dumps(sorted({n for n in names if os.path.lexists('/dev/' + n)})))\n"
    )
    outcome = await _sandbox(tmp_path, None).run(script, stdout_max_bytes=65536)

    assert (outcome.ending, outcome.exit_code) == ("exited", 0)
    assert json.loads(outcome.stdout) == ["urandom"]


# Stand-in launchers that stop before the script, each with its own stderr.
_SAYS = "sys.stderr.write('first line\\nlauncher: no namespace here\\n\\n')\nraise SystemExit(1)\n"
_FATAL = (
    "sys.stderr.write('Fatal Python error: no random numbers\\n'\n"
    "                 'Python runtime state: preinitialized\\n\\n')\n"
    "raise SystemExit(1)\n"
)


@pytest.mark.spec("MERISTEM-HARNESS-CYCLE-R103")
async def test_a_refusal_names_the_last_error_line_of_the_child(tmp_path: Path):
    work = tmp_path / "work"
    work.mkdir()
    for name, body, line in (
        ("says", _SAYS, "launcher: no namespace here"),
        ("fatal", _FATAL, "Fatal Python error: no random numbers"),
        ("silent", _FAILING, ""),
    ):
        tool = _launcher(tmp_path, name, body)
        expected = "SANDBOX_CAPABILITY_MISSING: netns" + (f": {line}" if line else "")
        probe = functools.partial(probe_layers, tool, work_root=work)
        # A run whose own child stops, and a run the readiness probe refuses.
        for chosen in (tuple, probe):
            sandbox = _sandbox(work, None, probe=chosen, namespace_tool=tool)
            with pytest.raises(SandboxRefusal) as refused:
                await sandbox.run("pass\n", stdout_max_bytes=16)
            assert str(refused.value) == expected
            assert (refused.value.layers, refused.value.detail) == (("netns",), line)

    # The child's own check names itself, and the script's stderr is discarded.
    shared = _launcher(tmp_path, "shared", _SHARED)
    with pytest.raises(SandboxRefusal) as refused:
        await _sandbox(work, None, probe=tuple, namespace_tool=shared).run(
            "pass\n", stdout_max_bytes=16
        )
    assert refused.value.detail == "netns: the host network namespace is shared"
    noisy = "import sys\nsys.stderr.write('x' * 1_000_000)\nraise SystemExit(3)\n"
    outcome = await _sandbox(work, None).run(noisy, stdout_max_bytes=16)
    assert (outcome.ending, outcome.exit_code, outcome.stdout) == ("exited", 3, b"")
    assert list(work.iterdir()) == []
