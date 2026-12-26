"""Every tool that the harness offers describes each parameter (MERISTEM-RUN-R032)."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from typing import Any

import program_support
import pytest
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import FunctionModel

from meristem.graph.executor import run
from meristem.graph.own_settings import own_plan
from meristem.graph.state import RunRequest
from meristem.harness.client_capabilities import ClientCapabilityToolset
from meristem.harness.coding_toolset import CodingConfig, CodingToolset
from meristem.harness.program_tool import ProgramCalls
from meristem.host_ports import HostPorts
from meristem.rlm.runner import config_of, run_rlm

pytestmark = pytest.mark.spec("MERISTEM-RUN-R032")
#: Any one of these says what a value can be.
_SAYS = ("type", "anyOf", "oneOf", "allOf", "$ref", "enum", "const")
_CLIENT = ("read_file", "search_files", "apply_patch", "write_file", "run_command")


def undescribed(schema: Any, path: str = "") -> Iterator[str]:
    """Each place of a schema where a model has to guess what belongs there."""
    if not isinstance(schema, Mapping) or not any(key in schema for key in _SAYS):
        yield path or "the parameters"
        return
    if schema.get("type") == "array" and "prefixItems" not in schema:
        yield from undescribed(schema.get("items"), f"{path}[]")
    if path and schema.get("type") == "object" and not schema.get("properties"):
        yield f"{path} names no field"
    for group in ("properties", "$defs"):
        for name, part in schema.get(group, {}).items():
            yield from undescribed(part, f"{path}.{name}".lstrip("."))
    for group in ("anyOf", "oneOf", "allOf"):
        for part in schema.get(group, ()):
            yield from undescribed(part, path)


async def _offered(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """The schema of each tool that the harness itself can offer, by its name."""
    found: dict[str, Any] = {}

    def model(messages: Any, info: Any) -> ModelResponse:
        found.update((t.name, t.parameters_json_schema) for t in info.function_tools)
        if len(messages) == 1 and program_support.PROGRAM in found:
            return ModelResponse(
                parts=[ToolCallPart(program_support.PROGRAM, {"code": "1"})]
            )
        return ModelResponse(parts=[TextPart("done")])

    ran = ProgramCalls._run

    async def looked(calls: Any, ctx: Any, *rest: Any) -> Any:
        # The model reads the functions inside of a program as text; these are their schemas.
        inside = ctx.tool_manager.tools[program_support.PROGRAM].callable_defs
        found.update((name, d.parameters_json_schema) for name, d in inside.items())
        return await ran(calls, ctx, *rest)

    monkeypatch.setattr(ProgramCalls, "_run", looked)

    ports, answers = HostPorts(), FunctionModel(model)
    await run(RunRequest(task="t"), plan=own_plan(model=answers, steps=("t",)))
    await run_rlm("q", "text", config=config_of(own_plan(model=answers)), ports=ports)
    coding = CodingConfig(task_run=object())  # any value adds the tool
    for tools in (
        CodingToolset(coding, run_id="r", ports=ports),
        ClientCapabilityToolset(object(), _CLIENT, run_id="r", ports=ports),
    ):
        for name, tool in tools.tools.items():
            found[name] = tool.function_schema.json_schema
    return found


@pytest.mark.asyncio
async def test_no_tool_leaves_a_parameter_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    offered = await _offered(monkeypatch)
    assert {"update_plan", "sub_query", "run_edit_round", "run_task"} <= set(offered)
    assert set(_CLIENT) <= set(offered)
    found = {name: sorted(set(undescribed(schema))) for name, schema in offered.items()}
    assert {name: places for name, places in found.items() if places} == {}


@pytest.mark.parametrize(
    ("schema", "places"),
    [
        ({}, ["the parameters"]),
        ({"type": "object", "properties": {"items": {}}}, ["items"]),
        ({"type": "object", "properties": {"a": {"type": "array"}}}, ["a[]"]),
        (
            {"type": "object", "properties": {"a": {"anyOf": [{}, {"type": "null"}]}}},
            ["a"],
        ),
        ({"type": "array", "items": {"type": "string"}}, []),
        ({"type": "array", "items": {"type": "object"}}, ["[] names no field"]),
    ],
)
def test_the_check_finds_an_open_place(schema: Any, places: list[str]) -> None:
    assert list(undescribed(schema)) == places
