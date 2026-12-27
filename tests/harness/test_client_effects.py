"""Edits and commands on the client: one yes for one effect, and a whole answer."""

import asyncio
import json
from dataclasses import replace

import pytest

from meristem.harness.client_capabilities import (
    ClientCapabilityToolset,
    ClientToolLimits,
)
from meristem.host_ports import ClientCapabilityRefused, HostPorts, client_away

LIMITS = ClientToolLimits(
    timeout_seconds=0.05, command_seconds=0.05, setting_prefix="ACP_"
)


class Client:
    """A folder and one command, as the person's machine holds them."""

    def __init__(self, files=None, printed="done\n", *, hangs=False):
        self.files = dict(files or {})
        self.printed = printed
        self.hangs = hangs
        self.asked = []
        self.calls = []
        self.think = 0.0
        self.between = []
        #: The files whose reading this host asks about.
        self.secrets = set()

    async def permit(self, method, params):
        if method == "fs/read_text_file" and params["path"] not in self.secrets:
            return
        await asyncio.sleep(self.think)
        self.asked.append((method, dict(params)))
        if self.between:
            self.files.update(self.between.pop(0))

    async def call(self, method, params):
        self.calls.append(method)
        name = method.replace("/", "_")
        return await getattr(self, name)(params)

    async def fs_read_text_file(self, params):
        if params["path"] not in self.files:
            raise ClientCapabilityRefused("not_found")
        return self.files[params["path"]]

    async def fs_write_text_file(self, params):
        if self.files.get(params["path"]) != params["oldText"]:
            raise ClientCapabilityRefused("file_changed")
        self.files[params["path"]] = params["content"]
        return "written"

    async def terminal_create(self, params):
        return json.dumps({"terminalId": "t"})

    async def terminal_wait_for_exit(self, params):
        if self.hangs:
            await asyncio.Event().wait()
        return "{}"

    async def terminal_kill(self, params):
        return ""

    async def terminal_output(self, params):
        status = None if self.hangs else {"exitCode": 3}
        return json.dumps({"output": self.printed, "exitStatus": status})

    async def terminal_release(self, params):
        return ""


def tools(client, limits=LIMITS):
    names = ("read_file", "edit_file", "write_file", "run_command")
    return ClientCapabilityToolset(
        client, names, limits=limits, run_id="r", ports=HostPorts()
    )


@pytest.mark.spec("MERISTEM-RUN-R001.11.1")
async def test_the_time_a_person_needs_is_in_no_limit():
    client = Client({"a": "one"})
    client.think = 4 * LIMITS.timeout_seconds
    offered = tools(client)
    assert await offered.edit_file("a", "one", "two") == "written: a"
    assert "[exit code 3]" in await offered.run_command("make")
    assert client.files == {"a": "two"}


@pytest.mark.spec("MERISTEM-RUN-R001.11.1")
async def test_a_read_that_the_host_asks_about_waits_for_its_yes_without_a_limit():
    client = Client({".env": "KEY=1", "a": "one"})
    client.secrets.add(".env")
    client.think = 4 * LIMITS.timeout_seconds
    offered = tools(client)
    assert await offered.read_file("a") == "one"
    assert client.asked == []
    assert await offered.read_file(".env") == "KEY=1"
    assert client.asked == [("fs/read_text_file", {"path": ".env"})]


@pytest.mark.spec("MERISTEM-RUN-R001.11.1")
async def test_a_no_starts_nothing():
    class No(Client):
        async def permit(self, method, params):
            if method != "fs/read_text_file" or params["path"] in self.secrets:
                raise ClientCapabilityRefused("person_refused")

    client = No({"a": "one", ".env": "KEY=1"})
    client.secrets.add(".env")
    offered = tools(client)
    for answer in (
        await offered.write_file("a", "two"),
        await offered.run_command("make"),
        await offered.read_file(".env"),
    ):
        told = json.loads(answer)
        assert told["reason"] == "person_refused"
        assert "The person read this step and said no." in told["said"]
    assert client.files == {"a": "one", ".env": "KEY=1"}
    assert client.calls == ["fs/read_text_file"]


@pytest.mark.spec("MERISTEM-RUN-R001.11.1")
@pytest.mark.parametrize(
    ("reason", "said"),
    [
        ("person_refused", "said no"),
        ("outside_folder", "outside of the folder"),
        ("permission_denied", "A rule does not allow"),
        ("not_found", None),
    ],
)
async def test_the_model_reads_who_refused_a_step(reason, said):
    class Refuses(Client):
        async def permit(self, method, params):
            raise ClientCapabilityRefused(reason)

    told = json.loads(await tools(Refuses()).run_command("make"))
    assert told["reason"] == reason
    if said is None:
        assert "said" not in told
    else:
        assert said in told["said"]


@pytest.mark.spec("MERISTEM-RUN-R001.11.2")
async def test_a_command_brings_its_output_and_its_end():
    client = Client(printed="2 passed\n")
    assert await tools(client).run_command("pytest", ["-q"]) == (
        "2 passed\n[exit code 3]"
    )
    assert client.asked == [
        (
            "terminal/create",
            {
                "command": "pytest",
                "args": ["-q"],
                "outputByteLimit": LIMITS.output_bytes,
            },
        )
    ]
    assert client.calls[-1] == "terminal/release"


@pytest.mark.spec("MERISTEM-RUN-R001.11.2")
async def test_a_command_over_its_time_is_ended_and_what_it_printed_is_kept():
    client = Client(printed="line 1\n", hangs=True)
    answer = await tools(client).run_command("sleep")
    assert answer == "line 1\n[ended after 0.05 s; limit ACP_COMMAND_SECONDS]"
    assert client.calls[2:] == ["terminal/kill", "terminal/output", "terminal/release"]


@pytest.mark.spec("MERISTEM-RUN-R001.11.2")
async def test_a_stopped_run_releases_its_command():
    client = Client(hangs=True)
    running = asyncio.create_task(
        tools(client, replace(LIMITS, command_seconds=60)).run_command("serve")
    )
    while "terminal/wait_for_exit" not in client.calls:
        await asyncio.sleep(0)
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running
    assert client.calls[-1] == "terminal/release"


@pytest.mark.spec("MERISTEM-RUN-R001.11.3")
async def test_a_long_answer_is_cut_and_says_so():
    client = Client({"a": "é" * 10})
    answer = await tools(client, replace(LIMITS, output_bytes=5)).read_file("a")
    assert answer == "éé\n[cut: 4 of 20 bytes shown; limit ACP_OUTPUT_BYTES]"


@pytest.mark.spec("MERISTEM-RUN-R001.11.4")
async def test_an_edit_of_a_file_that_changed_meanwhile_asks_again():
    client = Client({"a": "one\ntail"})
    client.between = [{"a": "head\none\ntail"}]
    assert await tools(client).edit_file("a", "one", "two") == "written: a"
    assert client.files == {"a": "head\ntwo\ntail"}
    assert [asked["oldText"] for _method, asked in client.asked] == [
        "one\ntail",
        "head\none\ntail",
    ]


@pytest.mark.spec("MERISTEM-RUN-R001.11.4")
async def test_a_file_that_keeps_changing_is_given_up():
    client = Client({"a": "one"})
    client.between = [{"a": f"one {n}"} for n in range(9)]
    answer = await tools(client).edit_file("a", "one", "two")
    assert json.loads(answer)["reason"] == "file_changed"
    assert len(client.asked) == 3 and "two" not in client.files["a"]


@pytest.mark.spec("MERISTEM-RUN-R001.11.4")
@pytest.mark.parametrize(
    ("path", "old", "words"),
    [("a", "x", "2 places"), ("a", "y", "not in the file"), ("b", "x", "no such file")],
)
async def test_an_edit_that_does_not_fit_asks_nobody(path, old, words):
    client = Client({"a": "x x"})
    answer = json.loads(await tools(client).edit_file(path, old, "z"))
    assert answer["error"] == "edit_refused" and words in answer["reason"]
    assert client.asked == [] and client.files == {"a": "x x"}


@pytest.mark.spec("MERISTEM-RUN-R001.11.4")
async def test_a_new_file_and_every_place():
    client = Client({"a": "x x"})
    offered = tools(client)
    assert await offered.write_file("b", "new") == "written: b"
    assert await offered.edit_file("a", "x", "z", replace_all=True) == "written: a"
    assert client.files == {"a": "z z", "b": "new"}
    assert client.asked[0][1]["oldText"] is None


@pytest.mark.spec("MERISTEM-RUN-R001.11.3")
async def test_a_refusal_for_a_limit_of_the_host_names_its_setting():
    class Narrow(Client):
        async def permit(self, method, params):
            raise ClientCapabilityRefused("request_limit", limit="ACP_FRAME_BYTES")

    answer = json.loads(await tools(Narrow({"a": "one"})).write_file("a", "two"))
    assert (answer["reason"], answer["limit"]) == ("request_limit", "ACP_FRAME_BYTES")
    small = replace(LIMITS, request_bytes=8)
    answer = json.loads(await tools(Client(), small).read_file("a long name"))
    assert (answer["reason"], answer["limit"]) == ("request_limit", "ACP_REQUEST_BYTES")


@pytest.mark.spec("MERISTEM-RUN-R001.11.1")
async def test_the_time_in_which_nobody_is_at_the_client_is_in_no_limit():
    class Away(Client):
        async def terminal_wait_for_exit(self, params):
            with client_away():
                await asyncio.sleep(4 * LIMITS.command_seconds)
            return await super().terminal_wait_for_exit(params)

    ended = await tools(Away()).run_command("make")
    assert ended == "done\n[exit code 3]"
    # Whoever is back has the time that was left, and no more.
    late = await tools(Away(hangs=True)).run_command("make")
    assert "limit ACP_COMMAND_SECONDS" in late
    with client_away():
        pass
