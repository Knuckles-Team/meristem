"""Disposable sandbox for a code step's script (MERISTEM-HARNESS-CYCLE-R103).

One sandbox runs one received Python script and is disposed when the step
ends, on every path. The script runs as its own process in its own process
group, in a fresh empty working directory, with an empty environment plus the
allowlist the run passes, and ``PWD`` naming that directory (the launcher sets
it); no host variable is inherited (the interpreter may still coerce a C
locale to ``LC_CTYPE=C.UTF-8`` by itself). Only its stdin and stdout pipes
reach the harness; the script's stderr is discarded. What the launcher and the
interpreter write to stderr before the script starts is read for one purpose:
its last error line is the reason a refusal carries.

On Linux five layers confine it, each required, applied before the script's
first line runs:

* its own network namespace and mount view, made by an unprivileged
  namespace launcher (``bwrap``): no interface other than the namespace's own
  loopback, so no route to the host or beyond; the only paths in view are the
  runtime paths (read-only), the working directory, the random device
  ``/dev/urandom`` (an interpreter built without ``getrandom`` cannot start
  without it; nothing else of ``/dev`` is in view) and the one door socket,
  bind-mounted at ``DOOR_SOCKET_PATH`` and named to the script in
  ``DOOR_SOCKET_ENV``. The child verifies the namespace before anything else;
* resource limits: ``memory_bytes`` as the address-space limit,
  ``process_count`` as the task limit, a CPU backstop from ``wall_time_ms``,
  no core files; a value is only ever lowered, never raised;
* ``no_new_privs``;
* Landlock: read-only access to the listed runtime paths and the random
  device, full access to the
  working directory only, no TCP bind or connect at all, and no abstract Unix
  socket or signal outside the sandbox;
* a seccomp filter: no program start, no process other than a thread, no
  socket other than a Unix stream socket, no signal to another process, no
  tracing and no namespace, mount or io_uring escape.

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
import stat
import sys
import tempfile
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

LAYERS = ("netns", "rlimits", "no_new_privs", "landlock", "seccomp")

# Where the door socket appears inside the sandbox, and the variable that
# names it to the script.
DOOR_SOCKET_PATH = "/run/door.sock"
DOOR_SOCKET_ENV = "ARBORA_DOOR_SOCKET"

# The one device in view: the random source of an interpreter without getrandom.
_RANDOM_DEVICE = "/dev/urandom"
# How much of the pre-start stderr is kept, and of its last error line passed on.
_STDERR_TAIL = 4096
_DETAIL_MAX = 512

# Top-level links a merged-usr system resolves its loader through.
_SYSTEM_LINKS = ("/bin", "/sbin", "/lib", "/lib32", "/lib64", "/libx32")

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
        self.detail = detail
        reason = ": ".join(part for part in (", ".join(self.layers), detail) if part)
        super().__init__(f"{code}: {reason}")


class MissingLayers(tuple[str, ...]):
    """The missing layer names, with the child's own last error line."""

    detail: str

    def __new__(cls, layers: Iterable[str], detail: str = "") -> MissingLayers:
        missing = super().__new__(cls, layers)
        missing.detail = detail
        return missing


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


def _kernel_layers() -> tuple[str, ...]:
    """Name each kernel layer this platform cannot provide, without a launch.

    The default probe of a sandbox, whose own launch is the namespace trial.
    """
    if not sys.platform.startswith("linux"):
        return LAYERS
    missing: list[str] = []
    if _syscall_table() is None:
        missing.append("seccomp")
    if _landlock_abi() < _LANDLOCK_NET_ABI:
        missing.append("landlock")
    return tuple(missing)


# The trial child's script: the door socket must be in its mount view.
_TRIAL_SCRIPT = (
    "import os, stat\n"
    f"mode = os.stat(os.environ[{DOOR_SOCKET_ENV!r}]).st_mode\n"
    "print('ok' if stat.S_ISSOCK(mode) else 'no door')\n"
)


def probe_layers(
    namespace_tool: Path | str | None = None,
    *,
    deadline_s: float = 5.0,
    work_root: Path | str | None = None,
) -> tuple[str, ...]:
    """Name each layer a code step could not get here, by a real trial launch.

    The kernel layers are checked in place. ``netns`` is checked by launching
    one trivial child through the same launcher and argv a sandbox uses, with
    a door socket bind-mounted: the child verifies it sits in a fresh network
    namespace, applies every layer and confirms the door socket is in view.
    An absent launcher, a launch that fails, a child left in the launching
    namespace, a missing door socket, or no answer within ``deadline_s``
    seconds each name ``netns``; a child that stops at another layer names it.
    The returned names carry, as ``detail``, the last error line of a trial
    child that stopped before its script.
    """
    missing = set(_kernel_layers())
    detail = ""
    if "netns" not in missing:
        launched = _trial_launch(namespace_tool, deadline_s, work_root)
        missing.update(launched)
        detail = launched.detail
    return MissingLayers((layer for layer in LAYERS if layer in missing), detail)


def _trial_launch(
    namespace_tool: Path | str | None,
    deadline_s: float,
    work_root: Path | str | None,
) -> MissingLayers:
    import socket
    import subprocess

    root = Path(tempfile.mkdtemp(prefix="program-sandbox-probe-", dir=work_root))
    try:
        door_path = root / "door.sock"
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as door:
            # Bind through the directory's descriptor: a socket path is
            # limited to 108 bytes, a work root is not.
            root_fd = os.open(root, os.O_PATH | os.O_DIRECTORY | os.O_CLOEXEC)
            try:
                door.bind(f"/proc/self/fd/{root_fd}/{door_path.name}")
            finally:
                os.close(root_fd)
            sandbox = ProgramSandbox(
                SandboxLimits(
                    memory_bytes=512 * 1024 * 1024,
                    wall_time_ms=max(1, math.ceil(deadline_s * 1000)),
                    process_count=8,
                    grace_ms=0,
                ),
                runtime_paths=python_runtime_paths(),
                door_socket=door_path,
                env={},
                namespace_tool=namespace_tool,
            )
            tool = sandbox.namespace_tool
            if tool is None or not os.access(tool, os.X_OK):
                return MissingLayers(("netns",))
            sandbox.workdir = root / "work"
            sandbox.workdir.mkdir()
            discard = os.open(os.devnull, os.O_WRONLY)
            try:
                child = subprocess.Popen(
                    sandbox._launch_argv(str(tool), sandbox.workdir),
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    cwd=sandbox.workdir,
                    env=sandbox.env,
                    pass_fds=(discard,),
                    start_new_session=True,
                )
            except OSError as exc:
                return MissingLayers(("netns",), str(exc)[:_DETAIL_MAX])
            finally:
                os.close(discard)
            config = sandbox._config(_TRIAL_SCRIPT, discard).encode("utf-8") + b"\n"
            try:
                stdout, stderr = child.communicate(config, timeout=deadline_s)
            except subprocess.TimeoutExpired:
                with contextlib.suppress(ProcessLookupError, PermissionError):
                    os.killpg(child.pid, signal.SIGKILL)
                _, stderr = child.communicate()
                return MissingLayers(("netns",), _last_error_line(stderr))
            code = child.wait()
    finally:
        shutil.rmtree(root, ignore_errors=True)
    if stdout == _READY + b"ok\n" and code == 0:
        return MissingLayers(())
    if not stdout.startswith(_READY):
        return MissingLayers((_layer_for_exit(code),), _last_error_line(stderr))
    return MissingLayers(("netns",))


class ProgramSandbox:
    """One disposable sandbox for one script."""

    def __init__(
        self,
        limits: SandboxLimits,
        *,
        runtime_paths: Iterable[Path | str],
        door_socket: Path | str | None,
        env: Mapping[str, str],
        work_root: Path | str | None = None,
        probe: Callable[[], Sequence[str]] = _kernel_layers,
        namespace_tool: Path | str | None = None,
    ) -> None:
        self.limits = limits
        self.runtime_paths = tuple(Path(path) for path in runtime_paths)
        self.door_socket = Path(door_socket) if door_socket is not None else None
        self.env = dict(env)
        if self.door_socket is not None:
            self.env[DOOR_SOCKET_ENV] = DOOR_SOCKET_PATH
        self.work_root = Path(work_root) if work_root is not None else None
        self._probe = probe
        tool = namespace_tool if namespace_tool is not None else shutil.which("bwrap")
        self.namespace_tool = Path(tool) if tool is not None else None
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
        probed = self._probe()
        detail = getattr(probed, "detail", "")
        missing = list(probed)
        tool = self.namespace_tool
        if tool is None or not os.access(tool, os.X_OK):
            missing.insert(0, "netns")
        if missing:
            raise SandboxRefusal("SANDBOX_CAPABILITY_MISSING", missing, detail)
        self.workdir = Path(
            tempfile.mkdtemp(prefix="program-sandbox-", dir=self.work_root)
        )
        # The child moves its stderr here before the script's first line.
        discard = os.open(os.devnull, os.O_WRONLY)
        try:
            self._process = await asyncio.create_subprocess_exec(
                *self._launch_argv(str(tool), self.workdir),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=self.workdir,
                env=self.env,
                pass_fds=(discard,),
                start_new_session=True,
            )
        finally:
            os.close(discard)
        self.pid = self._process.pid
        stdin = self._process.stdin
        if stdin is None:
            raise RuntimeError("the sandbox stdin pipe is missing")
        stdin.write(self._config(script, discard).encode("utf-8") + b"\n")
        # A child that already stopped is reported by ``wait``, with its reason.
        with contextlib.suppress(BrokenPipeError, ConnectionResetError):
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
        door = self.door_socket
        if door is not None and not (
            door.exists() and stat.S_ISSOCK(door.stat().st_mode)
        ):
            raise SandboxRefusal(
                "SANDBOX_ARGV_INVALID", detail=f"door is not a socket: {door}"
            )

    def _launch_argv(self, tool: str, workdir: Path) -> list[str]:
        """The namespace launcher's argv: a fresh namespace set and mount view."""
        module = str(Path(__file__).resolve())
        argv = [tool, "--unshare-all", "--die-with-parent"]
        argv += ["--dev-bind", _RANDOM_DEVICE, _RANDOM_DEVICE, "--proc", "/proc"]
        mounted = [str(path) for path in self.runtime_paths]
        for path in mounted:
            argv += ["--ro-bind", path, path]
        links = [link for link in _SYSTEM_LINKS if os.path.islink(link)]
        links += _symlinks_on_the_way(sys.executable)
        for link in dict.fromkeys(links):
            if not any(Path(link).is_relative_to(path) for path in mounted):
                argv += ["--symlink", os.readlink(link), link]
        argv += ["--ro-bind", module, module, "--bind", str(workdir), str(workdir)]
        if self.door_socket is not None:
            argv += ["--bind", str(self.door_socket), DOOR_SOCKET_PATH]
        return [*argv, "--chdir", str(workdir), "--", sys.executable, "-I", module]

    def _config(self, script: str, discard_fd: int) -> str:
        return json.dumps(
            {
                "script": script,
                "discard_fd": discard_fd,
                "runtime_paths": [str(path) for path in self.runtime_paths],
                "workdir": str(self.workdir),
                "host_netns": os.stat("/proc/self/ns/net").st_ino,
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
            tail = b""
            while process.stderr is not None and (
                chunk := await process.stderr.read(65536)
            ):
                tail = (tail + chunk)[-_STDERR_TAIL:]
            code = await process.wait()
            raise SandboxRefusal(
                "SANDBOX_CAPABILITY_MISSING",
                [_layer_for_exit(code)],
                _last_error_line(tail),
            )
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


def _symlinks_on_the_way(path: str) -> list[str]:
    """Every symbolic link met while resolving ``path``, so it resolves inside."""
    found: list[str] = []
    pending = [path]
    while pending and len(found) < 40:
        current = Path(os.path.abspath(pending.pop()))
        for index in range(2, len(current.parts) + 1):
            prefix = str(Path(*current.parts[:index]))
            if os.path.islink(prefix):
                found.append(prefix)
                target = os.path.join(os.path.dirname(prefix), os.readlink(prefix))
                rest = current.parts[index:]
                pending.append(str(Path(target, *rest)))
                break
    return found


def _last_error_line(stderr: bytes) -> str:
    """The child's own last error line, or nothing when it wrote none.

    An interpreter that cannot start prints its state after the error, so its
    ``Fatal Python error`` line is preferred over the lines that follow it.
    """
    text = stderr[-_STDERR_TAIL:].decode("utf-8", "replace")
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    fatal = [line for line in lines if line.startswith("Fatal Python error:")]
    return (fatal or lines)[-1][:_DETAIL_MAX] if lines else ""


def _layer_for_exit(code: int) -> str:
    """The layer a pre-ready exit names; the launcher failing names ``netns``."""
    index = code - _LAYER_EXIT_BASE
    return LAYERS[index] if 0 <= index < len(LAYERS) else "netns"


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
    clone_thread, af_unix, sock_stream = 0x10000, 1, 1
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
    # socket: a Unix stream socket only; the mount view holds one door socket.
    program += [
        (jeq, 0, 7, table.socket),
        (ld_w_abs, 0, 0, arg0),
        (jeq, 0, 4, af_unix),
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


def _install_landlock(runtime_paths: Sequence[str], workdir: str) -> None:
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
            (_RANDOM_DEVICE, read_only),
            (workdir, handled),
        ]:
            _landlock_path(libc, ruleset, path, rights, file_rights & handled)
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


def _verify_netns(host_netns: int) -> None:
    """Refuse unless this process sits in a fresh network namespace.

    The namespace must differ from the launching host's (a container's, when
    the run is inside one) and hold no interface other than its own loopback.
    """
    if os.stat("/proc/self/ns/net").st_ino == host_netns:
        raise OSError("netns: the host network namespace is shared")
    with open("/proc/net/dev", encoding="ascii") as handle:
        names = {line.split(":", 1)[0].strip() for line in handle.readlines()[2:]}
    if names - {"lo"}:
        raise OSError("netns: an interface other than loopback is present")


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
        lambda: _verify_netns(int(config["host_netns"])),
        lambda: _install_rlimits(config),
        _install_no_new_privs,
        lambda: _install_landlock(config["runtime_paths"], config["workdir"]),
        lambda: _install_seccomp(os.getpid()),
    ]
    for index, step in enumerate(steps):
        try:
            step()
        except (OSError, ValueError, AttributeError) as exc:
            os.write(2, f"{exc}\n".encode("utf-8", "replace"))
            os._exit(_LAYER_EXIT_BASE + index)


def _child_main() -> None:
    config = json.loads(sys.stdin.buffer.readline())
    _apply_layers(config)
    # From here on stderr is the script's, and the script's stderr is discarded.
    os.dup2(int(config["discard_fd"]), 2)
    os.close(int(config["discard_fd"]))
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
    "DOOR_SOCKET_ENV",
    "DOOR_SOCKET_PATH",
    "LAYERS",
    "MissingLayers",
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
