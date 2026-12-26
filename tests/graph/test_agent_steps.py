"""Steps of a received plan that agents of their own work on (MERISTEM-RUN-R034).

Every test drives the public run API with a scripted host. Waits are gated by events the
test owns; no test sleeps or reads a wall clock.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import Mapping
from typing import Any

import ports_support as support
import program_support
import pytest
from pydantic_ai.messages import ModelResponse, TextPart
from pydantic_ai.models.function import FunctionModel
from pydantic_ai.tools import Tool
from pydantic_ai.toolsets import FunctionToolset

from meristem.graph import (
    DependencyPlan,
    RunPlan,
    RunStatus,
    RunTask,
    ToolStep,
    ToolStepResult,
    iterate_run,
    run,
)
from meristem.graph.budget import SharedBudget
from meristem.graph.own_settings import own_budget, own_harness, own_plan
from meristem.graph.run_clock import RunClock, Wait
from meristem.host_ports import (
    AgentPin,
    AgentStep,
    AgentStepResult,
    ApprovalOutcome,
    DecisionVerdict,
    StepOutput,
)

pytestmark = pytest.mark.spec("MERISTEM-RUN-R034")

DONE = AgentStepResult("done", output="found")
FAILED = AgentStepResult("failed", reason="agent_gone")


def pin(name: str) -> AgentPin:
    return AgentPin(name, "1", f"sha256:{name}")


def agent(task_id: str, *deps: str, rank: int | None = None, **more: Any) -> RunTask:
    return RunTask(
        task_id,
        f"do {task_id}",
        depends_on=deps,
        agent=pin(f"agent-{task_id}"),
        start_rank=rank,
        **more,
    )


def answer(*deps: str, rank: int | None = None) -> RunTask:
    return RunTask("answer", "write", deps, start_rank=rank, starts_after="end")


class Host:
    """A scripted host: what each step ends with, and which steps are at work."""

    def __init__(self, ends: Mapping[str, Any] | None = None) -> None:
        self.ends = dict(ends or {})
        self.steps: list[AgentStep] = []
        self.at_work: set[str] = set()
        self.cancelled: list[str] = []
        self.gates: dict[str, asyncio.Event] = {}
        self.moved = asyncio.Event()
        support.PORTS.agent_steps = self.start

    @property
    def started(self) -> list[str]:
        return [step.task_id for step in self.steps]

    async def start(self, step: AgentStep) -> AgentStepResult:
        self.steps.append(step)
        self.at_work.add(step.task_id)
        self.moved.set()
        try:
            if step.task_id in self.gates:
                await self.gates[step.task_id].wait()
        except asyncio.CancelledError:
            self.cancelled.append(step.task_id)
            raise
        finally:
            self.at_work.discard(step.task_id)
        end = self.ends.get(step.task_id, DONE)
        if isinstance(end, Exception):
            raise end
        return end

    async def until(self, condition: Any) -> None:
        while not condition():
            self.moved.clear()
            await asyncio.wait_for(self.moved.wait(), timeout=2)


class Model:
    """Answers every request, and keeps what it was asked."""

    def __init__(self) -> None:
        self.prompts: list[str] = []

    async def __call__(self, messages: list[Any], info: Any) -> ModelResponse:
        self.prompts.append(str(messages[-1].parts[-1].content))
        return ModelResponse(parts=[TextPart("the answer")])


def plan_of(*tasks: RunTask, slots: int = 1, model: Any = None, **more: Any) -> RunPlan:
    return own_plan(
        model=FunctionModel(model or Model(), model_name="scripted"),
        dependency_plan=DependencyPlan(
            tasks=tasks,
            output_task_id=tasks[-1].task_id,
            max_concurrency=slots,
            plan_id="sha256:plan",
        ),
        **more,
    )


def started(plan: RunPlan) -> Any:
    return run(support.request("question", run_id="same-run"), plan=plan)


async def refused(plan: RunPlan, reason: str) -> None:
    result = await started(plan)
    assert result.status is RunStatus.FAILED
    assert reason in str(result.error)


async def events_of(plan: RunPlan) -> list[dict[str, Any]]:
    stream = iterate_run(support.request("question"), plan=plan)
    with contextlib.suppress(Exception):
        return [dict(event) async for event in stream]
    return []


def named(events: list[dict[str, Any]], kind: str) -> dict[str, dict[str, Any]]:
    return {event["task_id"]: event for event in events if event["type"] == kind}


async def test_each_step_runs_as_its_own_agent_and_independent_ones_overlap():
    host = Host()
    host.gates = {name: asyncio.Event() for name in "ab"}
    plan = plan_of(agent("a"), agent("b"), agent("c", "a", "b"), slots=1)
    running = asyncio.create_task(started(plan))
    await host.until(lambda: host.at_work == {"a", "b"})
    for gate in host.gates.values():
        gate.set()
    result = await running
    assert result.status is RunStatus.COMPLETED
    # The agents that ran are those that the plan names, each once, each for its step.
    assert {step.task_id: step.agent for step in host.steps} == {
        name: pin(f"agent-{name}") for name in "abc"
    }
    assert len(host.steps) == 3
    last = host.steps[-1]
    assert (last.prompt, last.plan_id) == ("do c", "sha256:plan")
    assert last.inputs == {
        "a": StepOutput("done", "found"),
        "b": StepOutput("done", "found"),
    }


@pytest.mark.parametrize("ranks", [(2, 0, 1), (0, 1, 2), (1, 1, 0)])
async def test_ready_steps_start_by_rank_and_then_as_declared(ranks):
    host = Host()
    names = "abc"
    first = [agent(name, rank=rank) for name, rank in zip(names, ranks, strict=True)]
    await started(plan_of(*first, answer(*names, rank=9)))
    wanted = sorted(names, key=lambda name: (ranks[names.index(name)], name))
    assert host.started == wanted


async def test_prompt_steps_with_one_slot_follow_the_rank():
    model = Model()
    tasks = [
        RunTask(name, f"say {name}", start_rank=rank)
        for name, rank in (("a", 2), ("b", 0), ("c", 1))
    ]
    end = RunTask("end", "end", ("a", "b", "c"), start_rank=3)
    await started(plan_of(*tasks, end, model=model))
    assert model.prompts[:3] == ["say b", "say c", "say a"]


async def test_a_failed_step_skips_what_needs_it_and_nothing_else():
    host = Host({"a": FAILED})
    model = Model()
    plan = plan_of(
        agent("a"), agent("b"), agent("c", "a"), agent("d", "c"), agent("e", "b"),
        answer("d", "e"), model=model,
    )  # fmt: skip
    events = await events_of(plan)
    assert sorted(host.started) == ["a", "b", "e"]
    skipped = named(events, "task_skipped")
    assert {key: event["reason"] for key, event in skipped.items()} == {
        "c": "needs:a",
        "d": "needs:a",
    }
    failed = named(events, "task_failed")["a"]
    assert failed["reason"] == "agent_gone"
    assert failed["agent"]["agent_id"] == "agent-a"
    # The step that writes the answer knows what is missing, and why.
    given = json.loads(model.prompts[-1].split("(data):\n")[1])
    assert given == {"d": {"missing": True, "reason": "needs:a"}, "e": "found"}
    assert events[-1]["status"] == "completed"


async def test_an_agent_can_start_after_the_end_of_others():
    host = Host({"a": FAILED})
    plan = plan_of(agent("a"), agent("b"), agent("c", "a", "b", starts_after="end"))
    result = await started(plan)
    assert result.status is RunStatus.COMPLETED
    assert host.steps[-1].inputs == {
        "a": StepOutput("missing", reason="agent_gone"),
        "b": StepOutput("done", "found"),
    }


@pytest.mark.parametrize(
    ("end", "reason"),
    [
        (FAILED, "agent_gone"),
        (AgentStepResult("refused", reason="AGENT_DIGEST_CHANGED"), "AGENT_DIGEST_CHANGED"),
        (AgentStepResult("cancelled", reason="stopped"), "stopped"),
        (RuntimeError("secret detail"), "AGENT_STEP_FAILED"),
        (None, "AGENT_STEP_FAILED"),
        (AgentStepResult("done", usage={"requests": -1}), "AGENT_STEP_FAILED"),
        (AgentStepResult("failed"), "AGENT_STEP_FAILED"),
    ],
)  # fmt: skip
async def test_a_run_whose_output_needs_a_missing_step_fails_with_its_reason(
    end, reason
):
    host = Host({"a": end})
    plan = plan_of(agent("a"), agent("b"), agent("c", "a", "b"))
    events = await events_of(plan)
    assert host.started == ["a", "b"]  # what does not need it goes on
    assert events[-1]["type"] == "error"
    assert f"AGENT_STEP_FAILED: a: {reason}" in events[-1]["error"]
    assert "secret detail" not in json.dumps(events, default=str)


async def test_a_tool_step_behind_a_missing_agent_does_not_hold_up_the_others():
    Host({"a": FAILED})
    called: list[str] = []

    async def caller(server, tool, arguments, task_id):
        called.append(task_id)
        return ToolStepResult(result=task_id)

    support.PORTS.caller = caller
    first = RunTask("first", depends_on=("a",), call=ToolStep("srv", "read"))
    second = RunTask("second", call=ToolStep("srv", "read"))
    events = await events_of(
        plan_of(agent("a"), first, second, answer("first", "second"))
    )
    assert called == ["second"]
    assert events[-1]["status"] == "completed"


async def test_the_answer_knows_of_an_arm_that_was_not_taken():
    host = Host()
    model = Model()

    async def decide(question, payload, task_id):
        return DecisionVerdict(taken_task_ids=("x",))

    support.PORTS.decision = decide
    arms = [{"target_task_id": name} for name in "xy"]
    fork = RunTask("fork", branch={"kind": "exclusive", "arms": arms})
    result = await started(
        plan_of(
            fork, agent("x", "fork"), agent("y", "fork"), answer("x", "y"), model=model
        )
    )
    assert result.status is RunStatus.COMPLETED
    assert host.started == ["x"]
    assert '"y": {"missing": true, "reason": "arm_not_taken"}' in model.prompts[-1]


async def test_waiting_agents_hold_neither_a_slot_nor_a_request():
    host = Host()
    names = ("a", "b", "c")
    host.gates = {name: asyncio.Event() for name in names}
    asked = asyncio.Event()
    model = Model()

    async def answering(messages, info):
        asked.set()
        return await model(messages, info)

    plan = plan_of(
        *(agent(name) for name in names),
        RunTask("own", "say it"),
        answer(*names, "own"),
        model=answering,
        budget=own_budget(max_concurrent_requests=1),
    )
    running = asyncio.create_task(started(plan))
    await asyncio.wait_for(asked.wait(), timeout=2)
    assert host.at_work == set(names)
    for gate in host.gates.values():
        gate.set()
    assert (await running).status is RunStatus.COMPLETED


async def test_the_use_of_a_child_counts_once_and_ends_the_run_at_its_bound():
    spent = AgentStepResult(
        "done", "found", usage={"requests": 3, "input_tokens": 40, "output_tokens": 2}
    )
    host = Host({"a": spent, "b": spent})
    chain = (agent("a"), agent("b", "a"), agent("c", "b"))
    result = await started(plan_of(*chain))
    assert (result.usage["requests"], result.usage["total_tokens"]) == (6, 84)

    host.steps.clear()
    bounded = plan_of(*chain, budget=own_budget(request_limit=4))
    result = await started(bounded)
    assert result.status is RunStatus.STOPPED_BUDGET
    assert host.started == ["a", "b"]


async def test_a_cancelled_run_ends_every_child_and_starts_nothing_more():
    host = Host()
    host.gates = {name: asyncio.Event() for name in "ab"}
    plan = plan_of(agent("a"), agent("b"), agent("c", "a", "b"))
    running = asyncio.create_task(started(plan))
    await host.until(lambda: len(host.at_work) == 2)
    running.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await running
    assert sorted(host.cancelled) == ["a", "b"]
    assert not host.at_work
    assert "c" not in host.started


async def test_a_plan_with_agents_needs_a_host_that_starts_them():
    support.PORTS.agent_steps = None
    asked = Model()
    await refused(plan_of(agent("a"), model=asked), "AGENT_STEPS_UNAVAILABLE")
    assert not asked.prompts


@pytest.mark.parametrize(
    "tasks",
    [
        (RunTask("a", "do", agent=AgentPin("x", "1", " ")),),
        (RunTask("a", "do", agent={"agent_id": "x"}),),  # type: ignore[arg-type]
        (RunTask("a", " ", agent=pin("x")),),
        (RunTask("a", "do", agent=pin("x"), call=ToolStep("srv", "read")),),
        (RunTask("a", "do", agent=pin("x"), approval={"approver_role": "owner"}),),
        (agent("a", rank=0), agent("b", "a")),
        (agent("a", rank=-1),),
        (agent("a", rank=True),),
        (agent("a", starts_after="end"),),
        (agent("a"), agent("b", "a", starts_after="later")),
        (
            agent("a"),
            RunTask("b", "", ("a",), ToolStep("srv", "read"), starts_after="end"),
        ),
        (
            RunTask(
                "a", branch={"kind": "parallel", "arms": [{"target_task_id": "b"}]}
            ),
            agent("b", "a", starts_after="end"),
        ),
    ],
)
async def test_a_step_that_is_no_step_is_refused_before_anything_starts(tasks):
    host = Host()
    support.PORTS.caller = lambda *_: None
    support.PORTS.approval = lambda *_: ApprovalOutcome("approve")
    await refused(plan_of(*tasks), "ValueError")
    assert not host.steps


async def test_waiting_for_a_child_is_not_bounded_as_waiting_for_a_place():
    async with asyncio.timeout(5):
        clock = RunClock(max_held_s=0.0)
        scope = asyncio.timeout(1000)
        async with clock.limited(scope):
            with clock.waiting(Wait.RUN):
                await asyncio.sleep(0)
                assert scope.when() is None


def test_a_bound_of_tool_calls_and_of_tokens_holds_for_children_too():
    from pydantic_ai.exceptions import UsageLimitExceeded
    from pydantic_ai.usage import RunUsage

    for budget, used in (
        (own_budget(tool_calls_limit=1), RunUsage(tool_calls=2)),
        (own_budget(total_tokens_limit=10), RunUsage(input_tokens=11)),
    ):
        with pytest.raises(UsageLimitExceeded):
            SharedBudget(budget).add_child(used)


class Store:
    """The checkpoint store of a host: it holds the last snapshot."""

    admission_identity = "admitted"

    def __init__(self, content: str | None = None) -> None:
        self.content = content

        @contextlib.asynccontextmanager
        async def scope(request, plan):
            yield self

        support.register_run_checkpoint_store(scope)

    async def restore(self) -> str | None:
        return self.content

    async def save(self, content: str) -> None:
        self.content = content


def interrupted_plan() -> RunPlan:
    return plan_of(
        agent("a", rank=0),
        agent("b", rank=1),
        agent("c", rank=2),
        agent("d", "b", rank=3),
        agent("e", "a", "c", rank=4),
        answer("d", "e", rank=5),
    )


async def stopped_while_c_works(host: Host) -> str:
    """The snapshot of a run whose process ended while only the child of ``c`` worked."""
    host.ends = {
        "a": AgentStepResult(
            "done", "part", output_ref="whole:a", child_run_id="run/a",
            usage={"requests": 2, "input_tokens": 7, "program_reads": 5},
        ),
        "b": FAILED,
    }  # fmt: skip
    host.gates = {"c": asyncio.Event()}
    store = Store()
    running = asyncio.create_task(started(interrupted_plan()))

    def settled() -> bool:
        states = json.loads(store.content or "{}").get("task_states", {})
        return (states.get("a"), states.get("d")) == ("done", "skipped")

    async with asyncio.timeout(2):
        while not settled():
            await asyncio.sleep(0)
    content = store.content
    assert content is not None
    running.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await running
    return content


async def test_a_restored_run_asks_again_only_for_the_child_at_work():
    first = Host()
    content = await stopped_while_c_works(first)
    assert first.started == ["a", "b", "c"]

    host = Host()
    store = Store(content)
    result = await started(interrupted_plan())
    assert result.status is RunStatus.COMPLETED
    assert host.started == ["c", "e"]
    assert host.steps[0] == first.steps[2]  # the same run and task name the same child
    assert host.steps[1].inputs["a"] == StepOutput("done", "part", "", "whole:a")
    # Two requests of the child of ``a`` and the one of the answer; nothing twice.
    assert result.usage["requests"] == 3
    assert result.program_calls == {"program_reads": 5, "program_changes": 0}
    kept = json.loads(store.content or "")
    assert kept["step_ends"]["a"]["child_run_id"] == "run/a"
    assert kept["step_ends"]["b"]["reason"] == "agent_gone"
    assert kept["step_ends"]["d"]["reason"] == "needs:b"


async def test_the_use_of_a_child_at_work_is_not_in_the_snapshot_yet():
    content = json.loads(await stopped_while_c_works(Host()))
    assert content["usage"]["requests"] == 2
    assert content["task_states"]["c"] == "active"


async def test_a_step_that_worked_itself_stays_uncertain_after_a_stop():
    asked = asyncio.Event()

    async def hanging(messages, info):
        asked.set()
        await asyncio.Event().wait()

    host = Host()
    host.gates = {"a": asyncio.Event()}
    store = Store()

    def plan(model: Any) -> RunPlan:
        return plan_of(
            agent("a"), RunTask("own", "say"), answer("a", "own"), model=model
        )

    running = asyncio.create_task(started(plan(hanging)))
    await asyncio.wait_for(asked.wait(), timeout=2)
    content = store.content
    running.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await running
    host.steps.clear()
    Store(content)
    await refused(plan(Model()), "uncertain effects")
    assert not host.steps


@pytest.mark.parametrize("change", ["agent", "rank", "condition"])
async def test_a_snapshot_belongs_to_the_agents_and_the_order_of_its_plan(change):
    def plan(**other: Any) -> RunPlan:
        last = {"starts_after": other.get("condition", "success")}
        return plan_of(
            agent("a", rank=other.get("rank", 0)),
            RunTask(
                "b", "do b", ("a",), agent=other.get("agent", pin("b")), start_rank=1,
                **last,
            ),
        )  # fmt: skip

    host = Host()
    store = Store()
    await started(plan())
    content = store.content
    other = {"agent": pin("other"), "rank": 5, "condition": "end"}[change]
    host.steps.clear()
    Store(content)
    await refused(plan(**{change: other}), "binding differs")
    assert not host.steps


class Pause:
    """The pause of a host: steps start only while it is open."""

    def __init__(self) -> None:
        self.open, self.asked = asyncio.Event(), 0
        self.open.set()
        support.PORTS.step_gate = self

    async def __call__(self, run_id: str) -> None:
        self.asked += 1
        await self.open.wait()


async def paused_after_a(host: Host, pause: Pause, plan: RunPlan) -> tuple[Any, Store]:
    """A run that was paused while ``a`` worked, and the end of ``a`` is recorded."""
    host.gates = {"a": asyncio.Event()}
    store = Store()
    running = asyncio.create_task(started(plan))
    await host.until(lambda: host.at_work == {"a"})
    pause.open.clear()
    host.gates["a"].set()
    async with asyncio.timeout(2):
        while json.loads(store.content or "{}")["task_states"].get("a") != "done":
            await asyncio.sleep(0)
    return running, store


@pytest.mark.spec("MERISTEM-RUN-R034.1")
async def test_a_paused_run_starts_nothing_and_goes_on_when_resumed():
    host, pause = Host(), Pause()
    plan = plan_of(agent("a"), agent("b", "a"), agent("c", "a"), agent("d", "b", "c"))
    running, _ = await paused_after_a(host, pause, plan)
    for _ in range(50):
        await asyncio.sleep(0)
    assert host.started == ["a"]
    pause.open.set()
    assert (await running).status is RunStatus.COMPLETED
    assert host.started == ["a", "b", "c", "d"]


@pytest.mark.spec("MERISTEM-RUN-R034.1")
async def test_a_run_that_stopped_while_paused_repeats_nothing():
    host, pause = Host(), Pause()
    plan = plan_of(agent("a"), agent("b", "a"))
    running, store = await paused_after_a(host, pause, plan)
    content = store.content
    running.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await running
    assert host.started == ["a"]
    pause.open.set()
    Store(content)
    assert (await started(plan)).status is RunStatus.COMPLETED
    assert host.started == ["a", "b"]


@pytest.mark.spec("MERISTEM-RUN-R034.1")
async def test_a_host_can_end_a_paused_run():
    async def too_long(run_id: str) -> None:
        raise RuntimeError("PAUSED_TOO_LONG")

    host = Host()
    support.PORTS.step_gate = too_long
    await refused(plan_of(agent("a")), "PAUSED_TOO_LONG")
    assert not host.steps


class NativeTools:
    """A host that serves both knowledge tools."""

    def available_tools(self) -> list[str]:
        return ["knowledge_flag", "skills_friction_report"]

    def build_toolset(self, names: list[str], _toolset_id: str) -> FunctionToolset[Any]:
        def served(target: str) -> str:
            """Say something about a target."""
            return target

        return FunctionToolset([Tool(served, name=name) for name in names])


@pytest.mark.spec("MERISTEM-RUN-R034.2")
@pytest.mark.parametrize("own_tools", [False, True])
async def test_the_run_that_writes_the_answer_is_offered_no_tool(
    own_tools, monkeypatch
):
    Host()
    monkeypatch.setattr(support.PORTS, "native", NativeTools())
    offered: list[set[str]] = []

    def model(_messages: list[Any], info: Any) -> ModelResponse:
        offered.append(set().union(*program_support.offered(info)))
        return ModelResponse(parts=[TextPart("the answer")])

    plan = plan_of(
        agent("a"),
        answer("a"),
        model=model,
        harness=own_harness(own_tools=own_tools),
    )
    # The host decides the plan, as in a served run.
    monkeypatch.setattr(support.PORTS, "decide", lambda _request: plan)
    result = await run(support.request("question", run_id="same-run"))
    assert result.output == "the answer"
    added = {
        *("update_plan", program_support.PROGRAM),
        *("knowledge_flag", "skills_friction_report"),
    }
    assert offered == [added if own_tools else set()]
