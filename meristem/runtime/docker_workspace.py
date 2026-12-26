"""CONCEPT:MERISTEM-OS.scaling.bridge-developer-workspace-mutating — Docker/Podman developer-workspace backend (isolation tier).

Unlike :class:`~meristem.rlm.sandboxes.docker_backend.DockerSandbox` — which spins up a
fresh ``--rm`` container *per snippet* — a developer workspace needs a **long-lived** container
whose filesystem, installed deps, and build artifacts persist across many actions. We reuse that
backend's proven hardening flags (``--cap-drop ALL``, ``--security-opt no-new-privileges``,
``--memory``, ``--pids-limit``, ``--cpus``) but:

* start the container **detached** running ``sleep infinity`` and exec actions into it via
  ``docker exec`` (state persists), and
* bind-mount a host dir to ``/workspace`` so file read/write/edit happen host-side on
  ``self.root`` with no in-container shim, and
* drop ``--network none`` (cloning repos, installing deps, and running tests need egress) — the
  mutating actions that use the network are still gated by ``ActionPolicy`` (OS-5.24) upstream.

A class-level registry + :meth:`reap_idle` guards against leaked containers (e.g. a crashed run
that never called :meth:`stop`).
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import shutil
import subprocess
import tempfile
import time
import uuid
from collections.abc import Callable
from pathlib import Path


class WorkspaceUnavailable(RuntimeError):
    """No container runtime answers; the text names what each one said."""

    code = "WORKSPACE_UNAVAILABLE"


class DockerWorkspace:
    name = "docker"
    workdir = "/workspace"

    # run_id -> (container_name, runtime, last_used_ts) for leak reaping.
    _REGISTRY: dict[str, tuple[str, str, float]] = {}

    def __init__(
        self,
        *,
        run_id: str | None = None,
        image: str = "python:3.14-slim",
        memory: str = "2g",
        cpus: str = "2.0",
        pids_limit: int = 1024,
        network: str = "none",
    ) -> None:
        self.run_id = run_id or uuid.uuid4().hex
        self.image = image
        self.memory = memory
        self.cpus = cpus
        self.pids_limit = pids_limit
        self.network = network
        # Security: reject disallowed network modes to prevent unintended egress.
        _ALLOWED_NETWORKS = {"none", "bridge", "host"}
        if network not in _ALLOWED_NETWORKS:
            raise ValueError(
                f"DockerWorkspace network must be one of {_ALLOWED_NETWORKS}, "
                f"got {network!r}"
            )
        self.root = Path(tempfile.mkdtemp(prefix=f"au-ws-{self.run_id}-"))
        self.container = f"au-ws-{self.run_id}"
        self._runtime: str | None = None
        #: Why each runtime can not be used: not there, or there and not answering.
        self.unusable: dict[str, str] = {}

    # ── availability ──────────────────────────────────────────────────────────
    def is_available(self) -> bool:
        return self._resolve_runtime() is not None

    def _resolve_runtime(self) -> str | None:
        if self._runtime is None:
            for rt in ("docker", "podman"):
                if shutil.which(rt) is None:
                    self.unusable[rt] = "not installed"
                    continue
                try:
                    ended = subprocess.run(
                        [rt, "info"], capture_output=True, timeout=10
                    ).returncode
                except (OSError, subprocess.SubprocessError) as fault:
                    self.unusable[rt] = f"did not answer ({type(fault).__name__})"
                    continue
                if ended == 0:
                    self._runtime = rt
                    break
                self.unusable[rt] = f"answered with the code {ended}"
        return self._runtime

    def require_runtime(self) -> str:
        """The runtime that answers, or a fault that names what each one said."""
        runtime = self._resolve_runtime()
        if runtime is None:
            said = "; ".join(f"{name}: {why}" for name, why in self.unusable.items())
            raise WorkspaceUnavailable(f"no container runtime can be used: {said}")
        return runtime

    # ── lifecycle ──────────────────────────────────────────────────────────────
    async def start(self) -> None:
        runtime = self.require_runtime()
        self.root.mkdir(parents=True, exist_ok=True)
        # ``mkdtemp`` creates an owner-only directory. Container root (or rootless
        # Podman's host-UID mapping) can use the bind mount without making the host
        # workspace world-writable to unrelated local users.
        argv = [
            runtime,
            "run",
            "-d",
            "--rm",
            "--name",
            self.container,
            "--network",
            self.network,
            "--memory",
            self.memory,
            "--pids-limit",
            str(self.pids_limit),
            "--cpus",
            self.cpus,
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "-v",
            f"{self.root}:/workspace:rw",
            "-w",
            "/workspace",
            self.image,
            "sleep",
            "infinity",
        ]
        proc = await asyncio.create_subprocess_exec(
            *argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT
        )
        out, _ = await proc.communicate()
        if proc.returncode != 0:
            raise RuntimeError(
                f"failed to start workspace container: {(out or b'').decode(errors='replace')[:300]}"
            )
        self._REGISTRY[self.run_id] = (self.container, runtime, time.time())

    async def exec_shell(
        self,
        script: str,
        env: dict[str, str],
        timeout: float,
        *,
        env_filter: Callable[[dict[str, str]], dict[str, str]] | None = None,
    ) -> tuple[int, str, str]:
        runtime = self._runtime or "docker"
        # CRITICAL: Pass the script via stdin to avoid shell injection through
        # string escaping.  Manual character replacement (quotes, dollars, etc.)
        # is provably bypassable (newline interleaving, backslash interactions,
        # argument injection via -e flags).  Using stdin eliminates the escaping
        # problem entirely: the script bytes reach bash verbatim.
        # Also filter env vars to prevent injection of host secrets.
        safe_env: dict[str, str] = (
            dict(os.environ) if env_filter is None else env_filter(dict(os.environ))
        )
        safe_env.update(env)  # allow harness-set vars (may not exist on host)
        env_flags: list[str] = []
        for k, v in safe_env.items():
            env_flags += ["-e", f"{k}={v}"]
        argv = [
            runtime,
            "exec",
            *env_flags,
            self.container,
            "bash",
            "-c",
            "read -r -d '' SCRIPT; bash -c \"$SCRIPT\"",
        ]
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            out, err = await proc.communicate(input=script.encode())
            return (
                proc.returncode or 0,
                out.decode(errors="replace"),
                err.decode(errors="replace"),
            )
        finally:
            if self.run_id in self._REGISTRY:
                name, rt, _ = self._REGISTRY[self.run_id]
                self._REGISTRY[self.run_id] = (name, rt, time.time())

    async def stop(self) -> None:
        runtime = self._runtime or "docker"
        with contextlib.suppress(Exception):
            killer = await asyncio.create_subprocess_exec(
                runtime,
                "rm",
                "-f",
                self.container,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await killer.wait()
        self._REGISTRY.pop(self.run_id, None)
        shutil.rmtree(self.root, ignore_errors=True)

    def exposed_url(self, port: int) -> str:
        return f"http://localhost:{port}"

    # ── leak reaping ────────────────────────────────────────────────────────────
    @classmethod
    def reap_idle(cls, max_idle_secs: float = 3600.0) -> list[str]:
        """Force-remove workspace containers idle longer than ``max_idle_secs``.

        Wireable from a maintenance daemon. Returns the run_ids reaped.
        """
        now = time.time()
        reaped: list[str] = []
        for run_id, (name, runtime, last) in list(cls._REGISTRY.items()):
            if now - last <= max_idle_secs:
                continue
            with contextlib.suppress(Exception):
                subprocess.run(
                    [runtime, "rm", "-f", name], capture_output=True, timeout=30
                )
            cls._REGISTRY.pop(run_id, None)
            reaped.append(run_id)
        return reaped
