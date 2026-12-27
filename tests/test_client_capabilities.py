"""Client tools run through the real agent loop without local effects."""

import asyncio
import json
from dataclasses import replace

import ports_support as support
import program_support
import pytest
from pydantic_ai.messages import ModelResponse, TextPart
from pydantic_ai.models.function import FunctionModel

from meristem import host_ports
from meristem.graph import run
from meristem.graph.own_settings import own_budget, own_harness, own_plan
from meristem.graph.state import RunStatus
from meristem.harness.client_capabilities import (
    ClientCapabilityToolset,
    ClientToolLimits,
)

#: What the client answers to a method that is not answered with the plain reply.
ANSWERS = {
    "terminal/create": '{"terminalId": "t1"}',
    "terminal/output": '{"output": "client reply", "exitStatus": {"exitCode": 0}}',
}


class Transport:
    def __init__(self, response="client reply", refusal=None):
        self.permits = []
        self.calls = []
        self.response = response
        self.refusal = refusal

    async def permit(self, method, params):
        self.permits.append((method, params))

    async def call(self, method, params):
        self.calls.append((method, params))
        if self.refusal:
            raise host_ports.ClientCapabilityRefused(self.refusal)
        return ANSWERS.get(method, self.response)


def scripted(tool, params, observed):
    async def model(messages, info):
        observed.append(program_support.offered(info))
        last = messages[-1].parts[-1]
        if getattr(last, "part_kind", "") == "tool-return":
            return ModelResponse(parts=[TextPart(str(last.content))])
        return ModelResponse(parts=[program_support.call(tool, params)])

    return FunctionModel(model)


@pytest.mark.spec("MERISTEM-RUN-R001.11")
@pytest.mark.parametrize(
    ("tool", "params", "methods", "output"),
    [
        (
            "read_file",
            {"path": "private.txt"},
            ["fs/read_text_file"],
            "client reply",
        ),
        (
            "write_file",
            {"path": "private.txt", "content": "secret"},
            ["fs/read_text_file", "fs/write_text_file"],
            "written: private.txt",
        ),
        ("search_files", {"pattern": "secret"}, ["fs/search_files"], "client reply"),
        ("apply_patch", {"patch": "private diff"}, ["fs/apply_patch"], "client reply"),
        (
            "run_command",
            {"command": "private-command"},
            [
                "terminal/create",
                "terminal/wait_for_exit",
                "terminal/output",
                "terminal/release",
            ],
            "client reply\n[exit code 0]",
        ),
    ],
)
async def test_real_run_binds_only_selected_tool(
    tool, params, methods, output, events, tmp_path
):
    transport, observed = Transport(), []
    plan = own_plan(
        model=scripted(tool, params, observed),
        steps=("do it",),
        harness=own_harness(client_tools=(tool,)),
        client_transport=transport,
    )
    support.register_run_decision_provider(lambda request: plan)
    result = await run(support.request(task="do it"))
    assert result.output == output
    assert observed == [({program_support.PROGRAM, "update_plan"}, {tool})] * 2
    assert [method for method, _params in transport.calls] == methods
    effect = next(
        sent
        for method, sent in transport.calls
        if method != "fs/read_text_file" or tool == "read_file"
    )
    assert all(effect[key] == value for key, value in params.items())
    assert list(tmp_path.iterdir()) == []
    trace = next(event for event in events if event["type"] == "client_capability")
    assert set(trace) == {
        "type",
        "run_id",
        "method",
        "request_bytes",
        "output_bytes",
        "outcome",
    }
    assert "private" not in json.dumps(trace) and "secret" not in json.dumps(trace)


@pytest.mark.spec("MERISTEM-RUN-R001.11")
@pytest.mark.parametrize(
    "reason",
    [
        "permission_required",
        "permission_denied",
        "person_refused",
        "outside_folder",
        "client_disconnected",
        "not_allowed",
        "not_recorded",
        "invalid_response",
    ],
)
async def test_refusal_never_approves_or_retries(reason, events):
    transport = Transport(refusal=reason)
    tools = ClientCapabilityToolset(
        transport, ("write_file",), run_id="run", ports=support.PORTS
    )
    assert json.loads(await tools.write_file("path", "content"))["reason"] == reason
    assert len(transport.calls) == 1
    assert events[-1]["outcome"] == reason


@pytest.mark.spec("MERISTEM-RUN-R001.11")
@pytest.mark.parametrize(
    ("limits", "response", "reason", "calls"),
    [
        (ClientToolLimits(request_bytes=1), "ok", "request_limit", 0),
        (ClientToolLimits(), None, "invalid_response", 1),
    ],
)
async def test_byte_limits_and_invalid_response(limits, response, reason, calls):
    transport = Transport(response)
    tools = ClientCapabilityToolset(
        transport, ("read_file",), limits=limits, run_id="r", ports=support.PORTS
    )
    assert json.loads(await tools.read_file("x"))["reason"] == reason
    assert len(transport.calls) == calls


@pytest.mark.spec("MERISTEM-RUN-R001.11")
async def test_transport_timeout_does_not_retry():
    class TimedOut(Transport):
        async def call(self, method, params):
            self.calls.append((method, params))
            raise TimeoutError

    transport = TimedOut()
    tools = ClientCapabilityToolset(
        transport, ("run_command",), run_id="r", ports=support.PORTS
    )
    assert json.loads(await tools.run_command("command"))["reason"] == "timeout"
    assert len(transport.calls) == 1


@pytest.mark.spec("MERISTEM-RUN-R001.11")
@pytest.mark.parametrize(
    "changes",
    [{"output_bytes": 0}, {"request_bytes": True}, {"timeout_seconds": float("nan")}],
)
def test_invalid_limits(changes):
    with pytest.raises(ValueError):
        replace(ClientToolLimits(), **changes)


@pytest.mark.spec("MERISTEM-RUN-R001.11")
async def test_missing_transport_fails_real_run(events):
    plan = own_plan(
        model=scripted("read_file", {}, []),
        steps=("q",),
        harness=own_harness(client_tools=("read_file",)),
    )
    support.register_run_decision_provider(lambda request: plan)
    result = await run(support.request(task="q"))
    assert result.status is RunStatus.FAILED
    assert "client_disconnected" in result.error


@pytest.mark.spec("MERISTEM-RUN-R001.11")
@pytest.mark.parametrize("selected", [("unknown",), ("read_file", "read_file")])
def test_unknown_or_duplicate_selection(selected):
    with pytest.raises(ValueError):
        ClientCapabilityToolset(Transport(), selected, run_id="r", ports=support.PORTS)


@pytest.mark.spec("MERISTEM-RUN-R001.11")
async def test_wait_limit_cancels_request_without_retry():
    cancelled = asyncio.Event()

    class Waiting(Transport):
        async def call(self, method, params):
            self.calls.append((method, params))
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

    transport = Waiting()
    tools = ClientCapabilityToolset(
        transport,
        ("read_file",),
        run_id="r",
        limits=ClientToolLimits(timeout_seconds=0.001),
        ports=support.PORTS,
    )
    assert json.loads(await tools.read_file("x"))["reason"] == "timeout"
    assert cancelled.is_set() and len(transport.calls) == 1


@pytest.mark.spec("MERISTEM-RUN-R001.11")
async def test_transport_exception_has_no_private_detail(events):
    class Broken(Transport):
        async def call(self, method, params):
            raise RuntimeError("private transport credential")

    tools = ClientCapabilityToolset(
        Broken(), ("read_file",), run_id="r", ports=support.PORTS
    )
    result = await tools.read_file("private path")
    assert json.loads(result)["reason"] == "transport_error"
    assert "private" not in result + json.dumps(events)


@pytest.mark.spec("MERISTEM-RUN-R001.11.1")
async def test_the_time_of_a_run_stands_still_while_a_person_is_asked():
    class Slow(Transport):
        async def permit(self, method, params):
            await asyncio.sleep(0.6)

    plan = own_plan(
        model=scripted("run_command", {"command": "make"}, []),
        steps=("do it",),
        budget=own_budget(timeout_seconds=0.3),
        harness=own_harness(client_tools=("run_command",)),
        client_transport=Slow(),
    )
    support.register_run_decision_provider(lambda request: plan)
    result = await run(support.request(task="do it"))
    assert result.output == "client reply\n[exit code 0]"
