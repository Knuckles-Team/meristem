"""CONCEPT:MERISTEM-OS.scaling.bridge-developer-workspace-mutating — Host-subprocess developer workspace.

This backend is intentionally scoped to an operator-authorized developer workspace; it is not
an RLM code sandbox and does not claim an isolation boundary. Use
:class:`~.docker_workspace.DockerWorkspace` when workspace isolation is required.
"""

from __future__ import annotations

import os
import shutil
import tempfile
from collections.abc import Callable
from pathlib import Path

from .workspace import run_shell_process


class LocalWorkspace:
    name = "local"

    def __init__(self, root: str | Path | None = None) -> None:
        self._owns_root = root is None
        self.root = (
            Path(root) if root is not None else Path(tempfile.mkdtemp(prefix="au-ws-"))
        )
        # For the local backend the execution-context path IS the host path.
        self.workdir = str(self.root)

    def is_available(self) -> bool:
        return shutil.which("bash") is not None

    async def start(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)

    async def exec_shell(
        self,
        script: str,
        env: dict[str, str],
        timeout: float,
        *,
        env_filter: Callable[[dict[str, str]], dict[str, str]] | None = None,
    ) -> tuple[int, str, str]:
        """Execute a shell script in the local workspace.

        Args:
            script: Shell script to execute.
            env: Environment variables to set (merged with filtered host env).
            timeout: Command timeout in seconds.
            env_filter: Optional callable that receives the full host environment
                dict and returns a restricted dict. Defaults to a strict allowlist
                of safe, non-secret environment variables. Set to ``None`` to inherit
                the full environment (not recommended for untrusted workspaces).

        **Security note:** The default ``env_filter`` restricts the workspace
        environment to a small set of known-safe variables to prevent agents
        from reading host secrets (API keys, tokens, credentials).  Pass
        ``env_filter=lambda e: e`` only when the workspace is fully trusted.
        """
        if env_filter is None:
            # Strict default: only pass through known-safe variables.
            # This prevents agent commands from reading host secrets.
            _SAFE_ENV = frozenset(
                {
                    "HOME",
                    "PATH",
                    "PWD",
                    "SHELL",
                    "LANG",
                    "LC_ALL",
                    "TERM",
                    "EDITOR",
                    "VISUAL",
                    "USER",
                    "HOSTNAME",
                    "PYTHONPATH",
                    "PYTHONHASHSEED",
                }
            )

            def env_filter(env_dict: dict[str, str]) -> dict[str, str]:
                return {  # type: ignore[misc]  # noqa: SIM118
                    k: v for k, v in env_dict.items() if k in _SAFE_ENV
                }

        return await run_shell_process(
            ["bash", "-c", script],
            timeout,
            cwd=str(self.root),
            env={**env_filter(dict(os.environ)), **env},
        )

    async def stop(self) -> None:
        if self._owns_root:
            shutil.rmtree(self.root, ignore_errors=True)

    def exposed_url(self, port: int) -> str:
        return f"http://localhost:{port}"
