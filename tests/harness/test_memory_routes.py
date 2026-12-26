"""The trajectory consumers (R039.1, R048.1 to R048.4)."""

from __future__ import annotations

import pytest
from support.scripted_port import ScriptedPort, answer

from meristem.graph.state import GraphState, RunStatus
from meristem.harness import trajectory as tj
from meristem.harness.run_lifecycle import ConsumerRefused


def _state(status=RunStatus.COMPLETED) -> GraphState:
    state = GraphState(run_id="r1", query="q")
    state.status = status
    return state


@pytest.mark.spec("MERISTEM-HARNESS-CYCLE-R039.1")
async def test_default_breadth_on_abstention_and_one_learn_per_branch():
    port = ScriptedPort(
        BranchOutcome=[
            answer({"breadth": 2}),
            answer(refusal="NO_OUTCOME_HISTORY"),
            answer(refusal="BREADTH_LIMIT_EXCEEDED"),
        ]
    )
    args = {"run_id": "r1", "max_concurrency": 4}
    assert await tj.plan_breadth(port, {}, **args) == 2
    assert await tj.plan_breadth(port, {}, **args) == 4
    with pytest.raises(ConsumerRefused):
        await tj.plan_breadth(port, {}, **args)

    async def branch(index):
        return {"branch": index}

    await tj.run_wave(port, run_id="r1", decision_id="d", breadth=2, run_branch=branch)
    assert port.names("log") == ["Learn"] * 3


@pytest.mark.spec("MERISTEM-HARNESS-CYCLE-R048.1")
async def test_every_request_carries_budget_decision():
    port = ScriptedPort(TaskPlan=answer({"decision_id": "dec-1", "count": 5}))
    budget = await tj.bind_budget(port, {}, run_id="r1")
    assert budget.tag({"n": 1}) == {"n": 1, "decision_id": "dec-1"}
    with pytest.raises(ConsumerRefused) as refused:
        tj.TrajectoryBudget("", 1).tag({})
    assert refused.value.code == "budget_decision_unbound"


@pytest.mark.spec("MERISTEM-HARNESS-CYCLE-R048.2")
def test_projection_applied_and_candidate_reinserted():
    order, digest = tj.apply_projection(
        ["a", "b"],
        {
            "order": ["b", "a"],
            "candidate": "c",
            "position": 1,
            "projection_digest": "p",
        },
    )
    assert order == ["b", "c", "a"] and digest == "p"


@pytest.mark.spec("MERISTEM-HARNESS-CYCLE-R048.3")
async def test_breadth_applied_and_receipt_returned():
    port = ScriptedPort()
    started: list[int] = []

    async def branch(index):
        started.append(index)
        return {"i": index}

    await tj.run_wave(port, run_id="r1", decision_id="d", breadth=3, run_branch=branch)
    assert started == [0, 1, 2]
    assert port.blobs[-1] == {
        "decision_id": "d",
        "branch_count": 3,
        "outcomes": [{"i": 0}, {"i": 1}, {"i": 2}],
    }


@pytest.mark.spec("MERISTEM-HARNESS-CYCLE-R048.4")
async def test_comparisons_and_revisions_bounded():
    port = ScriptedPort(pairwise_verdict=answer())
    revised: list[str] = []

    async def compare(left, right):
        return {"winner": left}

    async def revise(item):
        revised.append(item)

    args = {
        "run_id": "r1",
        "pairs": [("a", "b"), ("a", "c")],
        "compare": compare,
        "revise": revise,
    }
    verdicts = await tj.run_pairwise(port, revision_bound=1, revisions=["a"], **args)
    assert [v["pair"] for v in verdicts] == [["a", "b"], ["a", "c"]] and revised == [
        "a"
    ]
    with pytest.raises(ConsumerRefused) as refused:
        await tj.run_pairwise(port, revision_bound=1, revisions=["a", "b"], **args)
    assert refused.value.code == "revision_bound_exceeded"
