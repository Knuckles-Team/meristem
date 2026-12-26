"""The closed process in which a program of a run is interpreted (MERISTEM-RUN-R037.1).

``meristem-program-worker`` is started in the place of the interpreter. It closes its own
process and then becomes the interpreter, so the interpreter never runs unclosed:

* ``filter``: no new rights, and a list of the system calls that the interpreter needs.
  Everything else is refused, also what a later kernel adds. There is no socket, no new
  process, no signal to another process, no tracing and no change of a file. The one
  program start admitted is that of the interpreter: its name lies at a random address
  that is gone with the start.
* ``files``: the kernel's rule for files, where it has one: the system's libraries can be
  read and nothing else.
* ``namespaces``: a network of its own without an interface, where the host admits it.

``seal`` is the last step and comes from outside, when the interpreter has answered once
and before a program goes in: from then on the process can open nothing at all.

The module imports the standard library only: each worker pays its start.
"""

from __future__ import annotations

import json
import os
import secrets
import subprocess
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from types import MappingProxyType
from typing import Any

FILTER, FILES, NAMESPACES = "filter", "files", "namespaces"
#: The layers inside of the process, in the order in which health names them.
LAYERS = (FILTER, FILES, NAMESPACES)
LAUNCHER = "meristem-program-worker"
_PACKAGE = "meristem"
_INTERPRETER_PACKAGE, _INTERPRETER = "pydantic-monty-runtime", "monty"
_PROBE = "--probe"
#: The address space of a sealed worker; the bound of a program is far below it.
SPACE_BYTES = 4 * 1024**3
#: All its time of work: a worker whose harness was killed ends by itself.
WORK_SECONDS = 1_800

_ALLOW, _KILL = 0x7FFF0000, 0x80000000
#: "This kernel has no such call": a library then takes its older way or gives up.
_REFUSE = 0x00050000 | 38
_LOAD, _EQUAL, _FLOOR, _ANY_BIT, _RETURN = 0x20, 0x15, 0x35, 0x45, 0x06
_NUMBER, _ARCHITECTURE, _ARGUMENTS = 0, 4, 16
_CLONE_THREAD = 0x10000
#: Any way of opening that writes, makes, empties or appends.
_OPEN_CHANGES = 0o3 | 0o100 | 0o1000 | 0o2000 | 0o20000000

_ARCHITECTURES = MappingProxyType(
    {"x86_64": (0, 0xC000003E), "aarch64": (1, 0xC00000B7)}
)
#: On x86_64 a second table of calls starts here; none of it is needed.
_X32 = 0x40000000

#: The calls without a condition, by their numbers on x86_64 and aarch64.
_CALLS: Mapping[str, tuple[int | None, int | None]] = MappingProxyType(
    {
        "read": (0, 63),
        "write": (1, 64),
        "readv": (19, 65),
        "writev": (20, 66),
        "pread64": (17, 67),
        "close": (3, 57),
        "lseek": (8, 62),
        "fstat": (5, 80),
        "stat": (4, None),
        "lstat": (6, None),
        "newfstatat": (262, 79),
        "statx": (332, 291),
        "access": (21, None),
        "faccessat": (269, 48),
        "faccessat2": (439, 439),
        "poll": (7, None),
        "ppoll": (271, 73),
        "select": (23, None),
        "pselect6": (270, 72),
        "mmap": (9, 222),
        "mprotect": (10, 226),
        "munmap": (11, 215),
        "mremap": (25, 216),
        "madvise": (28, 233),
        "brk": (12, 214),
        "membarrier": (324, 283),
        "futex": (202, 98),
        "futex_waitv": (449, 449),
        "set_robust_list": (273, 99),
        "get_robust_list": (274, 100),
        "set_tid_address": (218, 96),
        "rseq": (334, 293),
        "arch_prctl": (158, None),
        "gettid": (186, 178),
        "getpid": (39, 172),
        "getppid": (110, 173),
        "rt_sigaction": (13, 134),
        "rt_sigprocmask": (14, 135),
        "rt_sigreturn": (15, 139),
        "sigaltstack": (131, 132),
        "restart_syscall": (219, 128),
        "sched_yield": (24, 124),
        "sched_getaffinity": (204, 123),
        "getcpu": (309, 168),
        "nanosleep": (35, 101),
        "clock_nanosleep": (230, 115),
        "clock_gettime": (228, 113),
        "clock_getres": (229, 114),
        "gettimeofday": (96, 169),
        "time": (201, None),
        "getrusage": (98, 165),
        "sysinfo": (99, 179),
        "uname": (63, 160),
        "getrandom": (318, 278),
        "getrlimit": (97, 163),
        "getuid": (102, 174),
        "geteuid": (107, 175),
        "getgid": (104, 176),
        "getegid": (108, 177),
        "getcwd": (79, 17),
        "exit": (60, 93),
        "exit_group": (231, 94),
    }
)

#: The calls with one argument that has to be one of these values: its place, the values.
#: ``None`` stands for the number of the process itself.
_ONLY_WITH: Mapping[
    str, tuple[tuple[int | None, int | None], int, tuple[int | None, ...]]
] = MappingProxyType(
    {
        # Duplicate a handle, and read or set its flags; never its owner or signal.
        "fcntl": ((72, 25), 1, (0, 1, 2, 3, 4, 1030)),
        # Whether it is a terminal, and its waiting.
        "ioctl": ((16, 29), 1, (0x5401, 0x5413, 0x5421, 0x5451)),
        # The name of a thread and of a piece of memory.
        "prctl": ((157, 167), 0, (15, 16, 0x53564D41)),
        "prlimit64": ((302, 261), 0, (0,)),
        "kill": ((62, 129), 0, (None,)),
        "tgkill": ((234, 131), 0, (None,)),
    }
)
_EXECVE, _CLONE = (59, 221), (56, 220)
#: How a file is opened, with the place of the flags.
_OPEN = (((2, None), 1), ((257, 56), 2))

_Step = tuple[int, int, int, int]


def _argument(place: int, high: bool = False) -> int:
    return _ARGUMENTS + 8 * place + (4 if high else 0)


def _when(number: int, body: list[_Step]) -> list[_Step]:
    """``body`` for this one call; it always ends with an answer."""
    return [(_LOAD, 0, 0, _NUMBER), (_EQUAL, 0, len(body), number), *body]


def _one_of(place: int, values: tuple[int, ...]) -> list[_Step]:
    steps: list[_Step] = [(_LOAD, 0, 0, _argument(place))]
    for value in values:
        steps += [(_EQUAL, 0, 1, value), (_RETURN, 0, 0, _ALLOW)]
    return [*steps, (_RETURN, 0, 0, _REFUSE)]


def _bits(place: int, bits: int, *, wanted: bool) -> list[_Step]:
    """Admit when one of ``bits`` is set (``wanted``) or when none of them is."""
    met, unmet = (_ALLOW, _REFUSE) if wanted else (_REFUSE, _ALLOW)
    return [
        (_LOAD, 0, 0, _argument(place)),
        (_ANY_BIT, 0, 1, bits),
        (_RETURN, 0, 0, met),
        (_RETURN, 0, 0, unmet),
    ]


def _start_at(address: int) -> list[_Step]:
    return [
        (_LOAD, 0, 0, _argument(0)),
        (_EQUAL, 0, 3, address & 0xFFFFFFFF),
        (_LOAD, 0, 0, _argument(0, high=True)),
        (_EQUAL, 0, 1, address >> 32),
        (_RETURN, 0, 0, _ALLOW),
        (_RETURN, 0, 0, _REFUSE),
    ]


def filter_program(machine: str, pid: int, address: int) -> list[_Step]:
    """The filter for ``machine``; a program starts only from ``address``."""
    column, architecture = _ARCHITECTURES[machine]
    steps: list[_Step] = [
        (_LOAD, 0, 0, _ARCHITECTURE),
        (_EQUAL, 1, 0, architecture),
        (_RETURN, 0, 0, _KILL),
        (_LOAD, 0, 0, _NUMBER),
    ]
    if machine == "x86_64":
        steps += [(_FLOOR, 0, 1, _X32), (_RETURN, 0, 0, _REFUSE)]
    for numbers in _CALLS.values():
        if (number := numbers[column]) is not None:
            steps += [(_EQUAL, 0, 1, number), (_RETURN, 0, 0, _ALLOW)]
    judged = [
        (numbers, _one_of(place, tuple(pid if v is None else v for v in values)))
        for numbers, place, values in _ONLY_WITH.values()
    ]
    judged += [
        (numbers, _bits(at, _OPEN_CHANGES, wanted=False)) for numbers, at in _OPEN
    ]
    judged.append((_CLONE, _bits(0, _CLONE_THREAD, wanted=True)))
    judged.append((_EXECVE, _start_at(address)))
    for numbers, body in judged:
        if (number := numbers[column]) is not None:
            steps += _when(number, body)
    return [*steps, (_RETURN, 0, 0, _REFUSE)]


def _libc() -> Any:
    import ctypes

    return ctypes.CDLL(None, use_errno=True)


def _checked(answer: int, what: str) -> int:
    import ctypes

    if answer < 0:
        number = ctypes.get_errno()
        raise OSError(number, f"{what}: {os.strerror(number)}")
    return answer


def _install_filter(libc: Any, program: list[_Step]) -> None:
    import ctypes

    class Step(ctypes.Structure):
        _fields_ = [
            ("code", ctypes.c_uint16),
            ("met", ctypes.c_uint8),
            ("unmet", ctypes.c_uint8),
            ("value", ctypes.c_uint32),
        ]

    class Program(ctypes.Structure):
        _fields_ = [("length", ctypes.c_uint16), ("steps", ctypes.POINTER(Step))]

    steps = (Step * len(program))(*(Step(*step) for step in program))
    whole = Program(len(program), steps)
    _checked(libc.prctl(22, 2, ctypes.byref(whole), 0, 0), "filter")


def _library_folders() -> list[str]:
    """Where the system keeps its libraries, with those that this process has loaded."""
    folders = {"/lib", "/lib64", "/usr/lib", "/usr/lib64"}
    with open("/proc/self/maps", encoding="utf-8") as maps:
        names = {line.split(None, 5)[-1].strip() for line in maps if ".so" in line}
    folders |= {os.path.dirname(name) for name in names if name.startswith("/")}
    return sorted({os.path.realpath(path) for path in folders if os.path.isdir(path)})


def _install_files(libc: Any, interpreter: str) -> None:
    """Read the libraries, start the interpreter, and nothing else in the file system."""
    import ctypes

    level = int(libc.syscall(444, None, 0, 1))
    if level < 1:
        raise OSError("the kernel has no rule for files")
    known = [13, 14, 15, 15, 16]
    handled = (1 << known[min(level, len(known)) - 1]) - 1
    groups = 3 if level >= 6 else 2 if level >= 4 else 1
    # Files, then the network (binding and connecting), then what reaches other processes.
    wanted = (ctypes.c_uint64 * 3)(handled, 0b11, 0b11)
    rules = _checked(int(libc.syscall(444, wanted, 8 * groups, 0)), "files")

    class Beneath(ctypes.Structure):
        _pack_ = 1
        _layout_ = "ms"
        _fields_ = [("rights", ctypes.c_uint64), ("folder", ctypes.c_int32)]

    execute, read = 1 << 0, 1 << 2
    paths = [*_library_folders(), "/etc/ld.so.cache", interpreter]
    try:
        for path in filter(os.path.exists, paths):
            handle = os.open(path, os.O_PATH | os.O_CLOEXEC)
            rule = Beneath(execute | read, handle)
            _checked(
                int(libc.syscall(445, rules, 1, ctypes.byref(rule), 0)), f"files {path}"
            )
            os.close(handle)
        _checked(int(libc.syscall(446, rules, 0)), "files")
    finally:
        os.close(rules)


def _new_namespaces(libc: Any) -> None:
    """A network, a host name and shared memory of its own, under the same user."""
    user, group = os.getuid(), os.getgid()
    _checked(
        libc.unshare(0x10000000 | 0x40000000 | 0x08000000 | 0x04000000), "own user"
    )
    for name, text in (
        ("uid_map", f"{user} {user} 1"),
        ("setgroups", "deny"),
        ("gid_map", f"{group} {group} 1"),
    ):
        handle = os.open(f"/proc/self/{name}", os.O_WRONLY)
        try:
            os.write(handle, text.encode())
        finally:
            os.close(handle)


def _reason(step: Callable[[], None]) -> str:
    """Why ``step`` is not possible here; nothing when it was done."""
    try:
        step()
    except (OSError, AttributeError) as error:
        return str(error) or type(error).__name__
    return ""


def _tried(step: Callable[[], None]) -> str:
    """The same, in a process that is thrown away: a half step would harm this one."""
    listen, tell = os.pipe()
    child = os.fork()
    if child == 0:
        os.write(tell, _reason(step).encode()[:500])
        os._exit(0)
    os.close(tell)
    with os.fdopen(listen, "rb") as heard:
        said = heard.read().decode("utf-8", "replace")
    os.waitpid(child, 0)
    return said


def _place(libc: Any, text: bytes) -> int:
    """The address of ``text`` at a random place that nobody can know."""
    import ctypes

    libc.mmap.restype = ctypes.c_void_p
    libc.mmap.argtypes = [ctypes.c_void_p, ctypes.c_size_t, *[ctypes.c_int] * 3]
    libc.mmap.argtypes += [ctypes.c_long]
    size = (len(text) // 4096 + 2) * 4096
    for _ in range(64):
        page = 0x100000000000 + (secrets.randbits(33) << 12)
        # Private, of its own, and only where nothing is yet.
        found = libc.mmap(page, size, 3, 0x02 | 0x20 | 0x100000, -1, 0)
        if found == page:
            address = page + secrets.randbelow(4096)
            ctypes.memmove(address, text, len(text))
            return address
    raise OSError("filter: no free place in memory")


def _close_process(libc: Any, interpreter: str) -> tuple[int, dict[str, str]]:
    """Close this process; the address of the interpreter, and each layer's reason."""
    import resource

    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    address = _place(libc, os.fsencode(interpreter) + b"\0")
    missing = {NAMESPACES: _tried(lambda: _new_namespaces(libc))}
    if not missing[NAMESPACES]:
        _new_namespaces(libc)
    _checked(libc.prctl(38, 1, 0, 0, 0), "no new rights")
    missing[FILES] = _reason(lambda: _install_files(libc, interpreter))
    machine = os.uname().machine
    if machine not in _ARCHITECTURES:
        raise OSError(f"filter: no list of calls for {machine}")
    _install_filter(libc, filter_program(machine, os.getpid(), address))
    return address, missing


def interpreter_path() -> str | None:
    """The interpreter, where the record of its package says that it was installed."""
    return _installed(_INTERPRETER_PACKAGE, _INTERPRETER)


def _installed(package: str, name: str) -> str | None:
    from importlib.metadata import distributions

    # A source folder beside the installed package has a record too, without programs.
    records = (one.files or () for one in distributions(name=package))
    found = (
        Path(str(f.locate())) for files in records for f in files if f.stem == name
    )
    return next((str(path.resolve()) for path in found if path.is_file()), None)


def worker_path() -> str | None:
    """What a pool starts as its worker; ``None`` where no program can run."""
    interpreter = interpreter_path()
    if interpreter is None or not sys.platform.startswith("linux"):
        return interpreter
    return _installed(_PACKAGE, LAUNCHER)


def missing_layers(command: str | None = None) -> dict[str, str]:
    """Each layer that a program does not get here, with the reason, by a real start."""
    if not sys.platform.startswith("linux"):
        return dict.fromkeys(LAYERS, f"{sys.platform} has none")
    command = command or _installed(_PACKAGE, LAUNCHER)
    if command is None or interpreter_path() is None:
        lacking = _PACKAGE if command is None else _INTERPRETER_PACKAGE
        why = f"the record of {lacking} names no program that is there"
        return dict.fromkeys(LAYERS, why)
    try:
        done = subprocess.run(
            [command, _PROBE], capture_output=True, env={}, timeout=20, check=True
        )
        said = json.loads(done.stdout)
    except subprocess.CalledProcessError as error:
        lines = error.stderr.decode("utf-8", "replace").strip().splitlines()
        return dict.fromkeys(LAYERS, lines[-1] if lines else "the worker did not start")
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        return dict.fromkeys(LAYERS, str(error))
    return {name: said[name] for name in LAYERS if said.get(name)}


def always_there() -> tuple[str, ...]:
    """The layers without which no program runs on this system."""
    return (FILTER,) if sys.platform.startswith("linux") else ()


def seal(pid: int | None) -> None:
    """Take from the worker the right to open anything; ``OSError`` when it can not."""
    if not sys.platform.startswith("linux"):
        return
    import resource

    if pid is None:
        raise OSError("the worker has no process")
    resource.prlimit(pid, resource.RLIMIT_AS, (SPACE_BYTES, SPACE_BYTES))
    resource.prlimit(pid, resource.RLIMIT_CPU, (WORK_SECONDS, WORK_SECONDS))
    resource.prlimit(pid, resource.RLIMIT_NOFILE, (0, 0))


def main() -> None:
    """Close this process and become the interpreter; an error starts nothing."""
    import ctypes

    interpreter = interpreter_path()
    if interpreter is None:
        sys.exit("the interpreter is not installed")
    libc = _libc()
    try:
        address, missing = _close_process(libc, interpreter)
    except OSError as error:
        sys.exit(str(error))
    if sys.argv[1:] == [_PROBE]:
        os.write(1, json.dumps(missing).encode())
        os._exit(0)
    texts = [os.fsencode(text) for text in (interpreter, *sys.argv[1:])]
    arguments = (ctypes.c_char_p * (len(texts) + 1))(*texts, None)
    nothing = (ctypes.c_char_p * 1)(None)
    libc.execve.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
    libc.execve(address, arguments, nothing)
    os.write(2, b"the interpreter did not start\n")
    os._exit(1)
