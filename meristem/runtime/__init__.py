"""Developer workspaces and their isolation backends.

Pillars: OS-5.33 (runtime/backends), ORCH-1.46 (action/observation protocol + dispatcher),
the provenance sink port. See ``.specify/design/os-5.33-developer-workspace-runtime``.

Typical use::

    from meristem.runtime import create_workspace
    from meristem.runtime.events import CmdRunAction, FileEditAction, TestRunAction

    ws = create_workspace(run_id="abc123")
    async with ws:
        await ws.act(CmdRunAction(command="git clone <repo> ."))
        await ws.act(FileEditAction(path="src/x.py", old="foo", new="bar"))
        obs = await ws.act(TestRunAction(selector="tests/test_x.py"))
        print(obs.passed, obs.failed)
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from .computer_use_tier import ComputerUseDriver

from .docker_workspace import DockerWorkspace, WorkspaceUnavailable
from .local_workspace import LocalWorkspace
from .provenance import ProvenanceMirror, ProvenanceSink
from .workspace import DevWorkspace, PolicyGate, WorkspaceBackend

__all__ = [
    "DevWorkspace",
    "DockerWorkspace",
    "LocalWorkspace",
    "ProvenanceMirror",
    "ProvenanceSink",
    "PolicyGate",
    "WorkspaceBackend",
    "WorkspaceUnavailable",
    "create_workspace",
]


def create_workspace(
    run_id: str | None = None,
    *,
    isolation: Literal["container", "host"] = "container",
    actor: str | None = None,
    policy_gate: PolicyGate | None = None,
    image: str = "python:3.14-slim",
    root: str | None = None,
    computer_use: ComputerUseDriver | None = None,
) -> DevWorkspace:
    """Build a :class:`DevWorkspace` with the isolation that was asked for.

    ``host`` runs the commands as this process on this machine, and only it takes a
    ``root``. Without a container runtime ``container`` never becomes ``host`` by itself.

    Raises:
        WorkspaceUnavailable: no container runtime answers.
        ValueError: ``root`` was given for a container.
    """
    rid = run_id or uuid.uuid4().hex
    backend: WorkspaceBackend
    if isolation == "host":
        backend = LocalWorkspace(root=root)
    elif root is not None:
        raise ValueError(
            "a container has a folder of its own; root needs host isolation"
        )
    else:
        container = DockerWorkspace(run_id=rid, image=image)
        container.require_runtime()
        backend = container
    return DevWorkspace(
        backend,
        run_id=rid,
        actor=actor,
        policy_gate=policy_gate,
        computer_use=computer_use,
    )
