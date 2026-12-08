"""The named "talk to the planet" run plan (:mod:`MERISTEM-RUN-R019`).

A second documented plan floor beside :func:`meristem.graph.state.default_run_plan`:
when the caller names this plan and no host decision provider is registered,
the run answers world questions through arbora's door. The served ``world.*``
family is the planet's door, and the plan's instructions state the agent sees
the whole fleet — blender for 3D, sql-mcp for analytics, world queries for the
planet — not just globe tools.

Meristem decides nothing here, as everywhere: the host may register a
decision provider and return any plan (this floor never applies over a
provider), and the plan claims no tool the host did not bind — ``tool_names``
are host operations bound through the native toolset provider, and the world
family is served by arbora (``ARBORA-WORLD-R001``..``R007``), never built
here.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .state import (
    DEFAULT_MAX_STEPS,
    HarnessConfig,
    RunBudget,
    RunPlan,
    RunPlanUnavailable,
    RunRequest,
    StopRule,
)

__all__ = [
    "PLAN_INSTRUCTIONS",
    "PLAN_NAME",
    "PLAN_SPECIALIST",
    "WORLD_QUERY_TOOLS",
    "names_plan",
    "planet_talk_run_plan",
]

#: The name the caller gives the request to receive this plan.
PLAN_NAME = "talk-to-the-planet"

#: The specialist name that also selects the plan.
PLAN_SPECIALIST = "planet-guide"

#: The served world-query family (arbora ``ARBORA-WORLD-R001``..``R007``):
#: the planet's door. Meristem serves none of them and imports no arbora
#: module; the host binds them through the native toolset provider.
WORLD_QUERY_TOOLS: tuple[str, ...] = (
    "world.bbox",
    "world.nearby",
    "world.track",
    "world.timeline",
    "world.layers.rollup",
    "world.entity.resolve",
)

#: The built-in directive, used when neither the request's specialist nor
#: ``config["planet_instructions"]`` names instructions.
PLAN_INSTRUCTIONS = (
    "You are talking to the planet through the one door. The served world "
    "queries are the globe's door: world.bbox, world.nearby, world.track, "
    "world.timeline, world.layers.rollup and world.entity.resolve answer "
    "from the durable world model, not from a feed window. You see the whole "
    "fleet, not just globe tools: blender for 3D, sql-mcp for analytics, "
    "world queries for the planet. Answer from what the host binds and the "
    "sources report; never invent a place, a fix or an event."
)


def names_plan(request: RunRequest) -> bool:
    """Whether the caller named this plan: the run metadata or the specialist."""
    if request.metadata.get("run_plan") == PLAN_NAME:
        return True
    return request.agent_name == PLAN_SPECIALIST


def planet_talk_run_plan(request: RunRequest, config: Mapping[str, Any]) -> RunPlan:
    """The named planet-talk plan, built like the documented fallback.

    * model: ``request.model_id``, else ``config["agent_model"]``; none fails closed;
    * instructions: the named specialist's prompt, else ``config["planet_instructions"]``, else :data:`PLAN_INSTRUCTIONS`;
    * steps: the task alone, prefixed by ``request.context`` when given;
    * tools: the served world family plus ``request.allowed_tools``, deduped, bound through the host — nothing is discovered;
    * budget, stop rule and harness: the module defaults, narrowed by ``request.max_steps`` and ``request.budget_tokens``.
    """
    model = request.model_id or config.get("agent_model")
    if not model:
        raise RunPlanUnavailable(
            "no model: register a run decision provider or name agent_model"
        )
    specialists = config.get("specialists") or {}
    instructions = str(
        specialists.get(request.agent_name)
        or config.get("planet_instructions")
        or PLAN_INSTRUCTIONS
    )
    prompt = request.task
    if request.context:
        prompt = f"{request.context}\n\n{request.task}"
    tools = list(WORLD_QUERY_TOOLS)
    for name in request.allowed_tools or ():
        if name not in tools:
            tools.append(name)
    return RunPlan(
        model=model,
        instructions=instructions,
        steps=(prompt,),
        tool_names=tuple(tools),
        budget=RunBudget(total_tokens_limit=request.budget_tokens),
        stop=StopRule(max_steps=request.max_steps or DEFAULT_MAX_STEPS),
        harness=HarnessConfig(response_format=request.response_format),
    )
