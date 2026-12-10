"""Disposable sandbox for a code step's script (MERISTEM-HARNESS-CYCLE-R103).

One sandbox runs one received Python script and is disposed when the step
ends, on every path. The script runs as its own process in its own process
group, in a fresh empty working directory, with an empty environment plus the
allowlist the run passes; no host variable is inherited (the interpreter may
still coerce a C locale to ``LC_CTYPE=C.UTF-8`` by itself). Only its stdin and
stdout pipes reach the harness; stderr is discarded.

On Linux four layers confine it, each required, applied in the child before
the script's first line runs:

* resource limits: ``memory_bytes`` as the address-space limit,
  ``process_count`` as the task limit, a CPU backstop from ``wall_time_ms``,
  no core files; a value is only ever lowered, never raised;
* ``no_new_privs``;
* Landlock: read-only access to the listed runtime paths, full access to the
  working directory only, and TCP connect only to the door's port;
* a seccomp filter: no program start, no process other than a thread, no
  socket other than TCP, no signal to another process, no tracing and no
  namespace, mount or io_uring escape.

A layer the platform cannot provide refuses ``SANDBOX_CAPABILITY_MISSING``
naming it before the script runs; there is no degraded path. The module uses
the standard library only, decides nothing and holds no store. Run as a
program it is the child side: it reads its configuration and the script from
stdin, applies the layers and runs the script.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import math
import os
import runpy
import shutil
import signal
import sys
import tempfile
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

LAYERS = ("rlimits", "no_new_privs", "landlock", "seccomp")

SandboxEnding = Literal["exited", "wall_time_exceeded", "memory_exceeded"]

# The child writes this byte once every layer is in place and before the
# script's first line, so the script cannot forge it.
_READY = b"\x01"
# Exit codes the child uses before the ready byte: one per missing layer.
_LAYER_EXIT_BASE = 100
# Exit code the child uses when the script ran out of its memory limit.
_MEMORY_EXIT = 88

_LANDLOCK_NET_ABI = 4


class SandboxRefusal(Exception):
    """A closed refusal raised before the script runs."""

    def __init__(self, code: str, layers: Sequence[str] = (), detail: str = "") -> None:
        self.code = code
        self.layers = tuple(layers)
        super().__init__(f"{code}: {', '.join(self.layers) or detail}")


@dataclass(frozen=True, slots=True)
class SandboxLimits:
    """The received limits (MERISTEM-HARNESS-CYCLE-R016.1)."""

    memory_bytes: int
    wall_time_ms: int
    process_count: int
    grace_ms: int

    @classmethod
    def from_quota(cls, quota: Any) -> SandboxLimits:
        """Take the four values of a received ``RuntimeQuota`` unchanged."""
        return cls(
            memory_bytes=quota.memory_bytes,
            wall_time_ms=quota.wall_time_ms,
            process_count=quota.process_count,
            grace_ms=quota.grace_ms,
        )


@dataclass(frozen=True, slots=True)
class DoorEndpoint:
    """The one served-operation address the script may connect to."""

    host: str
    port: int


@dataclass(frozen=True, slots=True)
class SandboxOutcome:
    """How the script ended and what it wrote to stdout."""

    ending: SandboxEnding
    exit_code: int | None
    stdout: bytes
    stdout_exceeded: bool


def python_runtime_paths() -> tuple[Path, ...]:
    """The read-only paths a script needs to run this interpreter.

    The interpreter's prefixes and the system library directories its
    extension modules link against. No home directory or store is listed
    unless the interpreter itself lives there.
    """
    candidates = {
        Path(sys.prefix),
        Path(sys.base_prefix),
        Path(sys.exec_prefix),
        Path(sys.base_exec_prefix),
        Path(os.path.realpath(sys.executable)).parent.parent,
    }
    for system in ("/lib", "/lib64", "/usr/lib", "/usr/lib64", "/usr/local/lib"):
        candidates.add(Path(system))
    resolved = {Path(os.path.realpath(path)) for path in candidates}
    return tuple(sorted(path for path in resolved if path.exists()))


def probe_layers() -> tuple[str, ...]:
    """Name each layer this platform cannot provide."""
    if not sys.platform.startswith("linux"):
        return LAYERS
    missing: list[str] = []
    if _syscall_table() is None:
        missing.append("seccomp")
    if _landlock_abi() < _LANDLOCK_NET_ABI:
        missing.append("landlock")
    return tuple(missing)


class ProgramSandbox:
    """One disposable sandbox for one script."""

    def __init__(
        self,
        limits: SandboxLimits,
        *,
        runtime_paths: Iterable[Path | str],
        door: DoorEndpoint | None,
        env: Mapping[str, str],
        work_root: Path | str | None = None,
        probe: Callable[[], Sequence[str]] = probe_layers,
    ) -> None:
        self.limits = limits
        self.runtime_paths = tuple(Path(path) for path in runtime_paths)
        self.door = door
        self.env = dict(env)
        self.work_root = Path(work_root) if work_root is not None else None
        self._probe = probe
        self.pid: int | None = None
        self.workdir: Path | None = None
        self._process: asyncio.subprocess.Process | None = None

    async def run(self, script: str, *, stdout_max_bytes: int) -> SandboxOutcome:
        """Start, wait and dispose on every path."""
        try:
            await self.start(script)
            return await self.wait(stdout_max_bytes=stdout_max_bytes)
        finally:
            await self.dispose()

    async def start(self, script: str) -> None:
        """Refuse or launch the confined script."""
        self._validate(script)
        missing = tuple(self._probe())
        if missing:
            raise SandboxRefusal("SANDBOX_CAPABILITY_MISSING", missing)
        self.workdir = Path(
            tempfile.mkdtemp(prefix="program-sandbox-", dir=self.work_root)
        )
        self._process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-I",
            str(Path(__file__).resolve()),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            cwd=self.workdir,
            env=self.env,
            start_new_session=True,
        )
        self.pid = self._process.pid
        stdin = self._process.stdin
        if stdin is None:
            raise RuntimeError("the sandbox stdin pipe is missing")
        stdin.write(self._config(script).encode("utf-8") + b"\n")
        await stdin.drain()
        stdin.close()

    async def wait(self, *, stdout_max_bytes: int) -> SandboxOutcome:
        """Wait for the script within ``wall_time_ms`` and name its ending."""
        process = self._require_process()
        try:
            async with asyncio.timeout(self.limits.wall_time_ms / 1000):
                return await self._collect(process, stdout_max_bytes)
        except TimeoutError:
            return SandboxOutcome("wall_time_exceeded", None, b"", False)

    async def dispose(self) -> None:
        """Terminate the group, wait the grace, kill it, reap and clean up."""
        process = self._process
        if process is not None and process.returncode is None:
            self._signal_group(signal.SIGTERM)
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(self.limits.grace_ms / 1000):
                    await process.wait()
        if process is not None:
            self._signal_group(signal.SIGKILL)
            await process.wait()
        if self.workdir is not None:
            shutil.rmtree(self.workdir, ignore_errors=True)

    def _validate(self, script: str) -> None:
        if not script.strip():
            raise SandboxRefusal("SANDBOX_ARGV_INVALID", detail="empty script")
        absent = [str(path) for path in self.runtime_paths if not path.exists()]
        if absent:
            raise SandboxRefusal("SANDBOX_ARGV_INVALID", detail=f"absent: {absent}")

    def _config(self, script: str) -> str:
        return json.dumps(
            {
                "script": script,
                "runtime_paths": [str(path) for path in self.runtime_paths],
                "workdir": str(self.workdir),
                "door_port": self.door.port if self.door is not None else None,
                "memory_bytes": self.limits.memory_bytes,
                "wall_time_ms": self.limits.wall_time_ms,
                "process_count": self.limits.process_count,
            }
        )

    def _require_process(self) -> asyncio.subprocess.Process:
        if self._process is None:
            raise RuntimeError("the sandbox was not started")
        return self._process

    async def _collect(
        self, process: asyncio.subprocess.Process, stdout_max_bytes: int
    ) -> SandboxOutcome:
        if process.stdout is None:
            raise RuntimeError("the sandbox stdout pipe is missing")
        ready = await process.stdout.read(1)
        if ready != _READY:
            code = await process.wait()
            raise SandboxRefusal("SANDBOX_CAPABILITY_MISSING", [_layer_for_exit(code)])
        stdout = await process.stdout.read(stdout_max_bytes + 1)
        exceeded = len(stdout) > stdout_max_bytes
        if exceeded:
            self._signal_group(signal.SIGKILL)
        else:
            # Drain to end of file so a script that keeps writing cannot stall.
            while await process.stdout.read(65536):
                exceeded = True
        code = await process.wait()
        if code == _MEMORY_EXIT:
            return SandboxOutcome("memory_exceeded", code, b"", exceeded)
        return SandboxOutcome("exited", code, stdout[:stdout_max_bytes], exceeded)

    def _signal_group(self, signum: signal.Signals) -> None:
        if self.pid is None:
            return
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(self.pid, signum)


def _layer_for_exit(code: int) -> str:
    index = code - _LAYER_EXIT_BASE
    return LAYERS[index] if 0 <= index < len(LAYERS) else "sandbox"


# ---------------------------------------------------------------------------
# Platform layers. Everything below runs in the child too, so it imports only
# the standard library.


@dataclass(frozen=True, slots=True)
class _SyscallTable:
    """Syscall numbers for one architecture; ``deny`` refuses outright."""

    machine: str
    audit_arch: int
    deny: tuple[int, ...]
    clone: int
    clone3: int
    socket: int
    self_target: tuple[int, ...]
    x32_floor: int | None


_TABLES = (
    _SyscallTable(
        machine="x86_64",
        audit_arch=0xC000003E,
        deny=(
            59,
            322,
            57,
            58,
            101,
            310,
            311,
            425,
            426,
            427,
            424,
            434,
            438,
            272,
            308,
            165,
            166,
            155,
            161,
            321,
            298,
            323,
            250,
            248,
            249,
            312,
            440,
            135,
            442,
            428,
            429,
            430,
            431,
            432,
            433,
            200,
        ),
        clone=56,
        clone3=435,
        socket=41,
        self_target=(62, 234, 129, 297),
        x32_floor=0x40000000,
    ),
    _SyscallTable(
        machine="aarch64",
        audit_arch=0xC00000B7,
        deny=(
            221,
            281,
            117,
            270,
            271,
            425,
            426,
            427,
            424,
            434,
            438,
            97,
            268,
            40,
            39,
            41,
            51,
            280,
            241,
            282,
            219,
            217,
            218,
            272,
            440,
            92,
            442,
            428,
            429,
            430,
            431,
            432,
            433,
            130,
        ),
        clone=220,
        clone3=435,
        socket=198,
        self_target=(129, 131, 138, 240),
        x32_floor=None,
    ),
)


def _syscall_table() -> _SyscallTable | None:
    machine = os.uname().machine
    return next((table for table in _TABLES if table.machine == machine), None)


def _libc() -> Any:
    import ctypes

    return ctypes.CDLL(None, use_errno=True)


def _landlock_abi() -> int:
    try:
        version = int(_libc().syscall(444, None, 0, 1))
    except (OSError, AttributeError):
        return 0
    return max(version, 0)


def _seccomp_program(
    table: _SyscallTable, own_pid: int
) -> list[tuple[int, int, int, int]]:
    """A seccomp BPF program as ``(code, jt, jf, k)`` instructions."""
    ld_w_abs, jeq, jge, jset, ret = 0x20, 0x15, 0x35, 0x45, 0x06
    alu_and = 0x54
    allow, kill = 0x7FFF0000, 0x80000000
    eperm, enosys = 0x00050000 | 1, 0x00050000 | 38
    clone_thread, af_inet, af_inet6, sock_stream = 0x10000, 2, 10, 1
    nr, arch, arg0, arg1 = 0, 4, 16, 24

    program = [
        (ld_w_abs, 0, 0, arch),
        (jeq, 1, 0, table.audit_arch),
        (ret, 0, 0, kill),
    ]
    program.append((ld_w_abs, 0, 0, nr))
    if table.x32_floor is not None:
        program += [(jge, 0, 1, table.x32_floor), (ret, 0, 0, eperm)]
    for number in table.deny:
        program += [(jeq, 0, 1, number), (ret, 0, 0, eperm)]
    program += [(jeq, 0, 1, table.clone3), (ret, 0, 0, enosys)]
    # clone: a thread only.
    program += [
        (jeq, 0, 4, table.clone),
        (ld_w_abs, 0, 0, arg0),
        (jset, 0, 1, clone_thread),
        (ret, 0, 0, allow),
        (ret, 0, 0, eperm),
    ]
    program.append((ld_w_abs, 0, 0, nr))
    # socket: TCP over IPv4 or IPv6 only; Landlock narrows connect to the door.
    program += [
        (jeq, 0, 8, table.socket),
        (ld_w_abs, 0, 0, arg0),
        (jeq, 1, 0, af_inet),
        (jeq, 0, 4, af_inet6),
        (ld_w_abs, 0, 0, arg1),
        (alu_and, 0, 0, 0xF),
        (jeq, 0, 1, sock_stream),
        (ret, 0, 0, allow),
        (ret, 0, 0, eperm),
    ]
    program += [(ret, 0, 0, allow)]
    # Signals: only to this process itself.
    for number in table.self_target:
        program[-1:-1] = [
            (ld_w_abs, 0, 0, nr),
            (jeq, 0, 4, number),
            (ld_w_abs, 0, 0, arg0),
            (jeq, 0, 1, own_pid),
            (ret, 0, 0, allow),
            (ret, 0, 0, eperm),
        ]
    return program


def _install_seccomp(own_pid: int) -> None:
    import ctypes

    table = _syscall_table()
    if table is None:
        raise OSError("seccomp: unsupported architecture")
    program = _seccomp_program(table, own_pid)

    class SockFilter(ctypes.Structure):
        _fields_ = [
            ("code", ctypes.c_uint16),
            ("jt", ctypes.c_uint8),
            ("jf", ctypes.c_uint8),
            ("k", ctypes.c_uint32),
        ]

    class SockFprog(ctypes.Structure):
        _fields_ = [("len", ctypes.c_uint16), ("filter", ctypes.POINTER(SockFilter))]

    filters = (SockFilter * len(program))(*(SockFilter(*item) for item in program))
    fprog = SockFprog(len(program), filters)
    pr_set_seccomp, seccomp_mode_filter = 22, 2
    if (
        _libc().prctl(pr_set_seccomp, seccomp_mode_filter, ctypes.byref(fprog), 0, 0)
        != 0
    ):
        raise OSError(ctypes.get_errno(), "seccomp")


def _install_no_new_privs() -> None:
    import ctypes

    if _libc().prctl(38, 1, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "no_new_privs")


def _fs_access(abi: int) -> tuple[int, int]:
    """All handled filesystem rights for ``abi`` and the read-only subset."""
    handled = (1 << 13) - 1
    if abi >= 2:
        handled |= 1 << 13
    if abi >= 3:
        handled |= 1 << 14
    if abi >= 5:
        handled |= 1 << 15
    read_only = (1 << 2) | (1 << 3)
    return handled, read_only


def _install_landlock(
    runtime_paths: Sequence[str], workdir: str, door_port: int | None
) -> None:
    import ctypes

    libc = _libc()
    abi = _landlock_abi()
    if abi < _LANDLOCK_NET_ABI:
        raise OSError("landlock: network rules unavailable")
    handled, read_only = _fs_access(abi)
    scoped = 0b11 if abi >= 6 else 0
    attr = (ctypes.c_uint64 * 3)(handled, 0b11, scoped)
    attr_size = 24 if abi >= 6 else 16
    ruleset = int(libc.syscall(444, ctypes.byref(attr), attr_size, 0))
    if ruleset < 0:
        raise OSError(ctypes.get_errno(), "landlock")
    try:
        file_rights = (1 << 0) | (1 << 1) | (1 << 2) | (1 << 14) | (1 << 15)
        for path, rights in [(p, read_only) for p in runtime_paths] + [
            (workdir, handled)
        ]:
            _landlock_path(libc, ruleset, path, rights, file_rights & handled)
        if door_port is not None:
            net = (ctypes.c_uint64 * 2)(1 << 1, door_port)
            if libc.syscall(445, ruleset, 2, ctypes.byref(net), 0) != 0:
                raise OSError(ctypes.get_errno(), "landlock door rule")
        if libc.syscall(446, ruleset, 0) != 0:
            raise OSError(ctypes.get_errno(), "landlock restrict")
    finally:
        os.close(ruleset)


def _landlock_path(
    libc: Any, ruleset: int, path: str, rights: int, file_rights: int
) -> None:
    import ctypes

    fd = os.open(path, os.O_PATH | os.O_CLOEXEC)
    try:
        if not os.path.isdir(path):
            rights &= file_rights

        class PathBeneath(ctypes.Structure):
            _pack_ = 1
            _fields_ = [
                ("allowed_access", ctypes.c_uint64),
                ("parent_fd", ctypes.c_int32),
            ]

        rule = PathBeneath(rights, fd)
        if libc.syscall(445, ruleset, 1, ctypes.byref(rule), 0) != 0:
            raise OSError(ctypes.get_errno(), f"landlock path {path}")
    finally:
        os.close(fd)


def _live_tasks_of_user() -> int:
    uid, count = os.getuid(), 0
    for entry in os.scandir("/proc"):
        if not entry.name.isdigit():
            continue
        with contextlib.suppress(OSError):
            if entry.stat().st_uid == uid:
                count += len(os.listdir(f"/proc/{entry.name}/task"))
    return count


def _lower(resource_id: int, value: int) -> None:
    import resource

    soft, hard = resource.getrlimit(resource_id)
    ceiling = hard if hard != resource.RLIM_INFINITY else value
    bound = min(value, ceiling)
    resource.setrlimit(resource_id, (bound, bound))


def _install_rlimits(config: Mapping[str, Any]) -> None:
    import resource

    _lower(resource.RLIMIT_AS, int(config["memory_bytes"]))
    _lower(resource.RLIMIT_CPU, math.ceil(int(config["wall_time_ms"]) / 1000) + 1)
    _lower(resource.RLIMIT_CORE, 0)
    # The task limit counts every task of the user; the script may add at most
    # ``process_count - 1`` threads beyond the ones alive now. Process creation
    # itself is refused by the seccomp layer.
    _lower(
        resource.RLIMIT_NPROC, _live_tasks_of_user() + int(config["process_count"]) - 1
    )


def _apply_layers(config: Mapping[str, Any]) -> None:
    steps: list[Callable[[], None]] = [
        lambda: _install_rlimits(config),
        _install_no_new_privs,
        lambda: _install_landlock(
            config["runtime_paths"], config["workdir"], config["door_port"]
        ),
        lambda: _install_seccomp(os.getpid()),
    ]
    for index, step in enumerate(steps):
        try:
            step()
        except (OSError, ValueError, AttributeError):
            os._exit(_LAYER_EXIT_BASE + index)


def _child_main() -> None:
    config = json.loads(sys.stdin.buffer.readline())
    _apply_layers(config)
    sys.stdout.buffer.write(_READY)
    sys.stdout.buffer.flush()
    script = Path(config["workdir"]) / "code_step.py"
    script.write_text(config["script"], encoding="utf-8")
    try:
        runpy.run_path(str(script), run_name="__main__")
    except MemoryError:
        os._exit(_MEMORY_EXIT)
    sys.stdout.flush()


__all__ = [
    "LAYERS",
    "DoorEndpoint",
    "ProgramSandbox",
    "SandboxEnding",
    "SandboxLimits",
    "SandboxOutcome",
    "SandboxRefusal",
    "probe_layers",
    "python_runtime_paths",
]


if __name__ == "__main__":
    _child_main()
