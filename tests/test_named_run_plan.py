"""A named run plan is the host's decision (MERISTEM-RUN-R019).

Which plan a name selects is a choice, and choices belong to medulla's
decision engine, reached through the host's run decision provider. The
harness applies the host's plan and holds no plan catalog: a named plan
without a provider refuses, and an unnamed request keeps the fallback.
"""

from __future__ import annotations

import pytest

from meristem.graph.executor import resolve_plan
from meristem.graph.own_settings import own_plan
from meristem.graph.state import RunPlanUnavailable, RunRequest
from meristem.host_ports import HostPorts

CONFIG = {"agent_model": "test-model"}
NAMED = {"run_plan": "talk-to-the-planet"}


@pytest.mark.spec("MERISTEM-RUN-R019")
async def test_a_named_plan_is_the_hosts_decision() -> None:
    # The host's decision provider answers the named plan; it is applied as is.
    decided = own_plan(model="host-model", steps=("host",), tool_names=("host.tool",))
    host = HostPorts(decide=lambda request: decided)
    hosted = await resolve_plan(
        RunRequest(task="x", metadata=NAMED, ports=host), CONFIG
    )
    assert hosted.model == "host-model"
    assert hosted.steps == ("host",)
    assert hosted.tool_names == ("host.tool",)

    # No provider: a named plan refuses, naming it; meristem has no catalog.
    with pytest.raises(RunPlanUnavailable, match="talk-to-the-planet"):
        await resolve_plan(RunRequest(task="x", metadata=NAMED), CONFIG)

    # No provider and no name: the documented fallback plan.
    plain = await resolve_plan(RunRequest(task="x"), CONFIG)
    assert plain.model == "test-model"
    assert plain.tool_names == ()
