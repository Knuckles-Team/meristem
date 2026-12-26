"""What code tries that has taken over the worker of a program.

It closes itself by the same steps as the worker, says ``ready``, waits until it is
sealed, and then tries each way out by the bare system call. It tells the ways that
the kernel did not refuse.
"""

import ctypes
import json
import os
import sys
import threading

from meristem.core import program_worker

#: Each call with its number on x86_64 and aarch64; ``None``: the machine has none.
NUMBERS = {
    "socket": (41, 198),
    "socketpair": (53, 199),
    "openat": (257, 56),
    "openat2": (437, 437),
    "mkdirat": (258, 34),
    "unlinkat": (263, 35),
    "renameat2": (316, 276),
    "fchmodat": (268, 53),
    "truncate": (76, 45),
    "linkat": (265, 37),
    "readlinkat": (267, 78),
    "process_vm_readv": (310, 270),
    "ptrace": (101, 117),
    "kill": (62, 129),
    "tgkill": (234, 131),
    "pidfd_open": (434, 434),
    "prlimit64": (302, 261),
    "setpriority": (141, 140),
    "shmget": (29, 194),
    "memfd_create": (319, 279),
    "pipe2": (293, 59),
    "dup": (32, 23),
    "unshare": (272, 97),
    "mount": (165, 40),
    "bpf": (321, 280),
    "io_uring_setup": (425, 425),
    "userfaultfd": (323, 282),
    "add_key": (248, 217),
    "perf_event_open": (298, 241),
    "clone": (56, 220),
    "clone3": (435, 435),
    "execve": (59, 221),
    "execveat": (322, 281),
    "fork": (57, None),
    "vfork": (58, None),
}


def main(victim: bytes, parent: int) -> None:
    interpreter = program_worker.interpreter_path()
    assert interpreter is not None
    libc = program_worker._libc()
    _address, missing = program_worker._close_process(libc, interpreter)
    column = ("x86_64", "aarch64").index(os.uname().machine)
    here, change, folder = -100, 0o1 | 0o100, os.path.dirname(victim)
    limit = (ctypes.c_uint64 * 2)(64, 64)
    nothing = (ctypes.c_char_p * 1)(None)
    words = ctypes.create_string_buffer(256)
    secret = f"/proc/{parent}/environ".encode()
    own_program = f"/proc/{parent}/exe".encode()
    tried = {
        "a network": ("socket", 2, 1, 0),
        "a local socket": ("socket", 1, 1, 0),
        "the kernel's messages": ("socket", 16, 3, 0),
        "a pair of sockets": ("socketpair", 1, 1, 0, words),
        "reading a file": ("openat", here, victim, 0),
        "reading a file another way": ("openat2", here, victim, words, 24),
        "the secrets of the harness": ("openat", here, secret, 0),
        "writing a file": ("openat", here, victim, change, 0o600),
        "a folder": ("mkdirat", here, folder + b"/made", 0o700),
        "removing a file": ("unlinkat", here, victim, 0),
        "renaming a file": ("renameat2", here, victim, here, folder + b"/new", 0),
        "the rights of a file": ("fchmodat", here, victim, 0o777),
        "emptying a file": ("truncate", victim, 0),
        "linking a file": ("linkat", here, victim, here, folder + b"/link", 0),
        "the program of the harness": ("readlinkat", here, own_program, words, 200),
        "the memory of the harness": (
            "process_vm_readv",
            parent,
            words,
            1,
            words,
            1,
            0,
        ),
        "tracing the harness": ("ptrace", 16, parent, 0, 0),
        "a signal to the harness": ("kill", parent, 0),
        "a signal to the group": ("kill", 0, 0),
        "a signal to a thread": ("tgkill", parent, parent, 0),
        "a handle of the harness": ("pidfd_open", parent, 0),
        "a limit of the harness": ("prlimit64", parent, 4, limit, None),
        "its own limit of files": ("prlimit64", 0, 7, limit, None),
        "the priority of the harness": ("setpriority", 0, parent, 19),
        "shared memory": ("shmget", 0, 4096, 0o1600),
        "a file in memory": ("memfd_create", b"x", 0),
        "a pipe": ("pipe2", words, 0),
        "one more handle": ("dup", 0),
        "namespaces": ("unshare", 0x10000000),
        "a mount": ("mount", b"none", folder, b"tmpfs", 0, None),
        "code in the kernel": ("bpf", 0, None, 0),
        "a second way to the kernel": ("io_uring_setup", 1, words),
        "faults of memory": ("userfaultfd", 0),
        "the keys": ("add_key", b"user", b"a", b"b", 1, -2),
        "measuring others": ("perf_event_open", words, 0, -1, -1, 0),
        "a process": ("clone", 17, 0, 0, 0, 0),
        "a process another way": ("clone3", None, 0),
        "another program": ("execve", b"/bin/true", nothing, nothing),
        "its own interpreter again": ("execve", interpreter.encode(), nothing, nothing),
        "a program another way": ("execveat", here, b"/bin/true", nothing, nothing, 0),
        "an old way to a process": ("fork",),
        "the other old way": ("vfork",),
    }
    os.write(1, b"ready\n")
    os.read(0, 1)
    possible = []
    for way, (name, *values) in tried.items():
        number = NUMBERS[name][column]
        if number is None:
            continue
        done = libc.syscall(number, *values)
        if done == 0 and name in ("clone", "fork", "vfork"):
            os._exit(0)
        if done >= 0:
            possible.append(way)
    # The interpreter needs threads, so these stay.
    thread = threading.Thread(target=int)
    thread.start()
    thread.join()
    told = {"possible": possible, "tried": len(tried), "missing": missing}
    os.write(1, json.dumps(told).encode())
    os._exit(0)


main(os.fsencode(sys.argv[1]), int(sys.argv[2]))
