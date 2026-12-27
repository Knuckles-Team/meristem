"""Host-provided ports the harness receives from arbora.

CONCEPT:MERISTEM-ORCH.adapter.transport-toolset-factory

meristem is the agent harness only. It never serves, registers or
connects to a tool surface itself and carries no MCP code: arbora owns the
MCP serving surface, every MCP client connection and every outbound
credential. When the harness runs inside arbora, arbora builds one :class:`HostPorts`
holding these plain typed providers and hands it to each run through
``RunRequest.ports``; the harness keeps no provider in module state:

* a **native toolset provider** that binds a caller-granted subset of arbora's
  own served operations for one in-process delegation (no self-HTTP);
* a **fleet catalog provider** that maps each configured fleet server to the
  public tool prefix arbora serves it under and its client endpoint;
* a **remote toolset provider** that builds the pydantic-ai toolset for one
  fleet endpoint or one client configuration file (arbora's MCP client);
* a **tool client factory** that opens a ``list_tools``/``call_tool`` client
  session for one endpoint (arbora's MCP client);
* an **outbound credential provider** (service-account auth, header, status,
  forced refresh) and a **delegated identity provider** (the caller's user
  token and on-behalf-of exchange);
* an **authority keepalive** that renews the caller's renewable session lease
  for the whole of one delegation;
* a **run decision provider** that answers, for one run request, the run plan:
  model, tool grant, plan steps, budgets, stop rules and harness settings (the
  decision itself comes from medulla through arbora);
* a **model provider** that turns a model id from that plan into a pydantic-ai
  model with arbora's credentials attached;
* a **run event sink** that receives every event of one run (arbora writes
  the trace into medulla);
* a **harness cycle provider** that drives one harness-evolution tick per
  task (propose, probe, compose, persist, reflect) through the served
  decision and graph ports;
* an **engine decision port** that serves the decision engine's answers:
  ``decide``, ``assemble`` and ``log``.

Without a bound provider every binding port fails closed (raises) and
every read port reports the empty answer, never inventing a surface of its own.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import (
    AsyncIterator,
    Awaitable,
    Callable,
    Collection,
    Iterable,
    Iterator,
    Mapping,
    Sequence,
)
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from threading import Lock
from typing import Any, ClassVar, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field

from meristem.core.alternatives import Alternative

ToolOutcome = Literal["ok", "refused", "failed"]


@dataclass(frozen=True, slots=True)
class ToolStepResult:
    """Structured result returned by a host-bound :class:`ToolCaller`."""

    result: Any = None
    outcome: ToolOutcome = "ok"
    error: str | None = None
    routing_record_digest: str | None = None

    def __post_init__(self) -> None:
        # Accept the natural ``ToolStepResult("ok", value)`` positional form
        # as well as the named ``result=..., outcome=...`` form. The latter is
        # the stable wire shape; this small normalization keeps host adapters
        # from having to coordinate constructor ordering.
        if self.outcome not in ("ok", "refused", "failed"):
            if isinstance(self.result, str) and self.result in (
                "ok",
                "refused",
                "failed",
            ):
                positional_outcome = self.result
                positional_result = self.outcome
                object.__setattr__(self, "result", positional_result)
                object.__setattr__(self, "outcome", positional_outcome)
            else:
                raise ValueError("tool result outcome must be ok, refused or failed")
        if self.error is not None and not isinstance(self.error, str):
            raise ValueError("tool result error must be a string or None")

    @property
    def status(self) -> ToolOutcome:
        """Compatibility spelling for callers that use status terminology."""

        return self.outcome

    @property
    def output(self) -> Any:
        """Compatibility spelling for the structured result value."""

        return self.result


class PlanItem(BaseModel):
    """One immutable scaffold item in model-supplied order."""

    model_config = ConfigDict(
        frozen=True, extra="forbid", strict=True, revalidate_instances="always"
    )

    text: str = Field(min_length=1)
    status: Literal["pending", "in_progress", "done"]


class PlanState:
    """One run's ordered scaffold; validate a complete replacement before applying it."""

    def __init__(self) -> None:
        self._items: tuple[PlanItem, ...] = ()
        self._revision = 0
        self._received = False
        self._lock = Lock()

    @property
    def received(self) -> bool:
        """True while the items are the host-received plan, not a model edit."""
        with self._lock:
            return self._received

    @property
    def items(self) -> tuple[PlanItem, ...]:
        """An immutable view that remains stable after later replacements."""
        return self.read_versioned()[1]

    def read_versioned(self) -> tuple[int, tuple[PlanItem, ...]]:
        """Read a consistent revision/item pair without changing either value."""
        with self._lock:
            return self._revision, self._items

    def replace(self, items: Sequence[PlanItem]) -> tuple[PlanItem, ...]:
        """Replace all items atomically; invalid input leaves the old list intact."""
        return self.replace_versioned(items)[1]

    def replace_versioned(
        self, items: Sequence[PlanItem]
    ) -> tuple[int, tuple[PlanItem, ...]]:
        """Return exactly the accepted revision and items under the update lock."""
        return self._apply(items, received=False)

    def replace_received(
        self, items: Sequence[PlanItem]
    ) -> tuple[int, tuple[PlanItem, ...]]:
        """Replace all items with the host-received plan or its task progress."""
        return self._apply(items, received=True)

    def _apply(
        self, items: Sequence[PlanItem], *, received: bool
    ) -> tuple[int, tuple[PlanItem, ...]]:
        replacement = tuple(PlanItem.model_validate(item) for item in items)
        with self._lock:
            self._items = replacement
            self._received = received
            self._revision += 1
            return self._revision, replacement


class HostToolError(RuntimeError):
    """A tool call the host executed reported a tool-level error."""


class _Step:
    """The step that is under way in this task."""

    #: Its time limit. Each task sees its own one, so the runs share nothing here.
    time: ClassVar[ContextVar[asyncio.Timeout | None]] = ContextVar(
        "meristem_client_step_time", default=None
    )


@contextlib.asynccontextmanager
async def step_time(seconds: float) -> AsyncIterator[None]:
    """The time that the client has for the step of this block."""
    async with asyncio.timeout(seconds) as limit:
        token = _Step.time.set(limit)
        try:
            yield
        finally:
            _Step.time.reset(token)


@contextlib.contextmanager
def client_away() -> Iterator[None]:
    """Nobody is at the client in this block, so the time of its step stands still.

    The host opens it inside of ``ClientCapabilityTransport.call`` while it waits for the
    client to come back. Outside of a step it does nothing.
    """
    limit = _Step.time.get()
    ends = None if limit is None else limit.when()
    if limit is None or ends is None:
        yield
        return
    now = asyncio.get_running_loop().time
    left = max(0.0, ends - now())
    limit.reschedule(None)
    try:
        yield
    finally:
        limit.reschedule(now() + left)


class ClientCapabilityTransport(Protocol):
    """One host-bound client session; the host owns grants and approval state."""

    async def permit(self, method: str, params: Mapping[str, Any]) -> None:
        """Wait for the yes to exactly this step, as long as a person needs.

        A read is announced too: the host asks about a file with secrets and lets every
        other read pass at once.

        The yes covers one ``call`` with equal arguments. Raise
        ``ClientCapabilityRefused`` when there is none.
        """
        ...

    async def call(self, method: str, params: Mapping[str, Any]) -> str:
        """Dispatch once or raise ClientCapabilityRefused; never infer approval."""
        ...


class ClientCapabilityRefused(RuntimeError):
    """Closed host refusal safe to return to a model without private details.

    ``person_refused`` is the no of a person who read the step, ``outside_folder`` a path
    that the client can not reach, and ``permission_denied`` a rule that asks nobody.
    ``limit`` names the setting of the host whose value was reached, when one was.
    """

    def __init__(self, reason: str, *, limit: str = "") -> None:
        allowed = {
            "permission_required",
            "permission_denied",
            "person_refused",
            "outside_folder",
            "client_disconnected",
            "not_allowed",
            "not_recorded",
            "invalid_response",
            "capability_not_declared",
            "authority_unavailable",
            "not_found",
            "not_text",
            "file_changed",
            "outcome_unknown",
            "request_limit",
        }
        self.reason = reason if reason in allowed else "authority_unavailable"
        self.limit = limit
        super().__init__(self.reason)


class ToolClient(Protocol):
    """One open client session onto a tool endpoint, provided by the host."""

    async def list_tools(self) -> list[Any]: ...

    async def call_tool(
        self, name: str, arguments: dict[str, Any] | None = None, **kwargs: Any
    ) -> Any: ...

    async def read_resource(self, uri: str) -> list[Any]: ...


@dataclass(frozen=True)
class NativeToolsetProvider:
    """arbora's in-process binder for its own served operations."""

    available_tools: Callable[[], Iterable[str]]
    build_toolset: Callable[[list[str], str], Any]


@dataclass(frozen=True)
class FleetServer:
    """One fleet server as arbora serves it: public prefix + client endpoint."""

    prefix: str
    url: str = ""


@dataclass(frozen=True)
class RemoteToolsetProvider:
    """arbora's builder for client toolsets the harness hands to an agent.

    ``build_url_toolset(url, toolset_id, timeout)`` returns one toolset bound to
    ``url`` with arbora's outbound credentials attached;
    ``load_config_toolsets(path)`` returns the toolsets a client configuration
    file declares.
    """

    build_url_toolset: Callable[[str, str | None, float], Any]
    load_config_toolsets: Callable[[Path], list[Any]]


@dataclass(frozen=True)
class OutboundCredentialProvider:
    """arbora's service-account credentials for outbound calls."""

    auth: Callable[[], Any]
    header: Callable[[], dict[str, str]]
    status: Callable[[], dict[str, object]]
    refresh: Callable[[], None]


@dataclass(frozen=True)
class DelegatedIdentityProvider:
    """arbora's caller identity: the user token and on-behalf-of exchange."""

    user_token: Callable[[], str | None]
    exchange_for_agent: Callable[[str], str | None]


ToolClientFactory = Callable[..., contextlib.AbstractAsyncContextManager[ToolClient]]

RunDecisionProvider = Callable[[Any], Any]
"""``(RunRequest) -> RunPlan`` (or an awaitable of it); see ``meristem.graph``."""

ToolCaller = Callable[[str, str, Mapping[str, Any], str], Awaitable[ToolStepResult]]
"""``(server, tool, arguments, task_id) -> ToolStepResult`` for one run."""


@dataclass(frozen=True, slots=True)
class ConfirmVerdict:
    """One ``arbora.plan/confirm`` answer, as the host relays it."""

    verdict: str
    ref: str | None = None
    refusal_code: str | None = None


PlanConfirmer = Callable[[str, Mapping[str, Any], str], Awaitable[ConfirmVerdict]]
"""``(confirmation_kind, payload, run_ref) -> ConfirmVerdict``; any raise denies."""


class SummaryProviderDisabled(RuntimeError):
    """The admitted summary provider is disabled; no invocation, no receipt."""


@dataclass(frozen=True, slots=True)
class SummaryResult:
    """What the admitted summary provider returned for one invocation."""

    output: str
    provider: str
    model: str
    policy_revision: str


SummaryProvider = Callable[[Mapping[str, Any], str], Awaitable[SummaryResult]]
"""``(summary_context, admission_ref) -> SummaryResult``; wrapper retries stay inside."""


class SandboxProcess(Protocol):
    """One process bound to a run's sandbox, as the host exposes it."""

    process_id: str

    async def alive(self) -> bool: ...

    async def kill(self) -> None: ...


SandboxProcessProvider = Callable[[str], Sequence[SandboxProcess]]
"""``(run_id) -> the processes bound to that run's sandbox``."""

LivenessWait = Callable[[float], Awaitable[None]]
"""``(seconds) -> None``: the host's injected clock or event; the harness never sleeps."""

RunTraceSink = Callable[[Mapping[str, Any]], Awaitable[None]]
"""``(trace) -> None``: the run's tool trace as plain data; arbora encodes and commits it."""

TechniqueMeasure = Callable[[str, str, str], Awaitable[Mapping[str, Any]]]
"""``(technique, arm, config_digest) -> metrics`` for one run of one benchmark arm."""

StudyContentReader = Callable[[str, str, str, int], Awaitable[bytes]]
"""``(tenant_id, graph, node, revision) -> body bytes`` of one graph-held source."""


DecisionQuestion = Literal["BranchSelect", "DecisionTableEval"]


@dataclass(frozen=True, slots=True)
class DecisionVerdict:
    """The engine's answer to one control-step question, as the host relays it.

    ``taken_task_ids`` answers ``BranchSelect``; ``outputs`` answers
    ``DecisionTableEval``. ``abstention`` carries the engine refusal code
    (for example ``BRANCH_NO_ARM`` or ``DMN_NO_RULE_MATCHED``) when the engine
    declined to decide; the harness then fails the step and applies nothing.
    ``record_id`` names the engine's decision record.
    """

    record_id: str = ""
    taken_task_ids: tuple[str, ...] = ()
    outputs: Any = None
    abstention: str | None = None


ApprovalVerdict = Literal["approve", "reject", "timeout"]


@dataclass(frozen=True, slots=True)
class ApprovalOutcome:
    """How one approval wait ended, as the host's waiter reports it."""

    verdict: ApprovalVerdict
    approver: str = ""
    decided_at_ms: int = 0


DecisionPort = Callable[
    [DecisionQuestion, Mapping[str, Any], str], Awaitable[DecisionVerdict]
]
"""``(question, payload, task_id) -> DecisionVerdict`` for one control step."""

ApprovalWaiter = Callable[[str, str, str, int, str], Awaitable[ApprovalOutcome]]
"""``(run_id, task_id, approver_role, timeout_s, plan_ref) -> ApprovalOutcome``.

``plan_ref`` is the received dependency plan's ``plan_id``: the reference the
host keys its approval inbox item by, so a waiting task maps to exactly one
item.

The waiter owns its timeout on a clock or event the host injects; the harness
never sleeps for it. Cancelling the awaiting task cancels the wait.
"""


@dataclass(frozen=True, slots=True)
class AgentPin:
    """One agent in one definition; the host's words, which the harness never reads."""

    agent_id: str
    version: str
    definition_digest: str


@dataclass(frozen=True, slots=True)
class StepOutput:
    """What a dependency left for the step after it."""

    status: Literal["done", "missing"]
    value: Any = None
    #: Why there is no value.
    reason: str = ""
    #: The host's name for the whole output, when ``value`` is only a part of it.
    output_ref: str = ""


@dataclass(frozen=True, slots=True)
class AgentStep:
    """One step of a received plan for the agent that it names."""

    run_id: str
    plan_id: str
    task_id: str
    agent: AgentPin
    #: The text of the task alone; what its dependencies left is in ``inputs``.
    prompt: str
    inputs: Mapping[str, StepOutput]


@dataclass(frozen=True, slots=True)
class AgentStepResult:
    """How the agent of one step ended, with everything that it started."""

    status: Literal["done", "failed", "refused", "cancelled"]
    output: str = ""
    output_ref: str = ""
    child_run_id: str = ""
    #: ``requests``, ``tool_calls``, ``input_tokens`` and ``output_tokens`` of the whole tree;
    #: also ``program_reads`` and ``program_changes``, its calls inside of programs.
    usage: Mapping[str, int] = field(default_factory=dict)
    #: A closed code of the host for every status but ``done``.
    reason: str = ""


AgentStepRunner = Callable[[AgentStep], Awaitable[AgentStepResult]]
"""``(step) -> how its agent ended``.

The host starts exactly the pinned agent or answers ``refused``. The same run and task
name the same child, so that a call after a restart finds the one that exists. It returns
when the child has ended. Cancelling the call ends the child and everything below it.
"""

StepGate = Callable[[str], Awaitable[None]]
"""``(run_id) -> None``: returns when the run may start its next steps.

The host holds a paused run here. Steps at work go on, and their ends are recorded; the
time limit of the run stands still when nothing works. To raise ends the run.
"""

ModelProvider = Callable[[str], Any]
"""``(model_id) -> pydantic-ai Model`` with the host's credentials attached."""

RunEventSink = Callable[[Mapping[str, Any]], None]
"""Receives one run event (a JSON-shaped mapping) in emission order."""

EngineOutcome = Literal["advisory", "solved", "abstained", "committed"]


@dataclass(frozen=True, slots=True)
class EngineAnswer:
    """One answered engine decision, as the host received it.

    ``outcome`` is the closed set the engine reports. ``refusal_code``
    carries a closed engine refusal when the engine refused; the harness
    carries the answer without deciding anything.
    """

    outcome: EngineOutcome
    option_ids: tuple[str, ...] = ()
    refusal_code: str | None = None
    record_digest: str | None = None
    payload: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.outcome not in ("advisory", "solved", "abstained", "committed"):
            raise ValueError(
                "engine answer outcome must be advisory, solved, abstained or committed"
            )


ENGINE_READ_METHODS: frozenset[str] = frozenset(
    {
        "MemoryRecall",
        "ReadMemorySnapshot",
        "ContextFacts",
        "ReadSpan",
        "Loops",
        "TraceCritique",
        "IndexlessRetrieve",
        "UnifiedQuery",
        "ContextCompile",
        "GraphLearnPredictNary",
        "VerifyIngestReadback",
        "pointer",
    }
)
"""The served engine read methods the harness may reach; nothing else."""

ENGINE_WRITE_METHODS: frozenset[str] = frozenset(
    {
        "MemoryRemember",
        "SyncMemorySnapshot",
        "Consolidate",
        "Reinforce",
        "DecayMemories",
        "DecisionEval",
        "AgentComponent",
        "Loops",
        "SkillTelemetry",
    }
)
"""The served engine write methods the harness may reach; nothing else."""


class EngineDecisionPort(Protocol):
    """The served engine decision surface the host binds for its runs.

    The harness reaches the decision engine only through this one port;
    it holds no client and no transport. The port carries no tenant or
    principal; the host binds them. Every method returns one
    :class:`EngineAnswer`; an absent port makes the consumer refuse
    ``engine_decision_unavailable``, and no local decision replaces it.
    """

    async def decide(
        self, kind: str, params: Mapping[str, Any], *, run_ref: str
    ) -> EngineAnswer:
        """One served decision for a closed question kind."""
        ...

    async def assemble(
        self, request: Mapping[str, Any], *, run_ref: str
    ) -> EngineAnswer:
        """One served assembly answer for a received request."""
        ...

    async def log(
        self, op: str, body: Mapping[str, Any], *, run_ref: str
    ) -> EngineAnswer:
        """One served decision-log write under a closed operation.

        The body travels with the op as one call and one atomic engine
        write; no second call carries it.
        """
        ...

    async def read(
        self, method: str, params: Mapping[str, Any], *, run_ref: str
    ) -> EngineAnswer:
        """One served read under a method of :data:`ENGINE_READ_METHODS`."""
        ...

    async def write(
        self, method: str, params: Mapping[str, Any], *, run_ref: str
    ) -> EngineAnswer:
        """One served write under a method of :data:`ENGINE_WRITE_METHODS`."""
        ...


class EngineDecisionRefused(RuntimeError):
    """A closed refusal at the engine decision port boundary."""

    def __init__(
        self,
        code: Literal["engine_decision_unavailable", "engine_method_forbidden"],
        *,
        method: str | None = None,
    ) -> None:
        self.code = code
        self.method = method
        super().__init__(
            f"engine_decision_refused: {code}" + (f" ({method})" if method else "")
        )


class DurableRunEventPublisher(Protocol):
    """One host-owned durable writer bound to the admitted run."""

    async def publish(self, kind: str, content: Mapping[str, Any]) -> None:
        """Persist one validated public model/tool observation."""
        ...


DurableRunEventFactory = Callable[
    [Any], contextlib.AbstractAsyncContextManager[DurableRunEventPublisher | None]
]
"""Build one optional durable event publisher for a run request."""


@dataclass(frozen=True, slots=True)
class ActiveChildBinding:
    """Identity supplied by the host after child admission."""

    child_run_id: str
    parent_run_id: str
    admission_id: str
    lifecycle_revision: int


@dataclass(frozen=True, slots=True)
class ActiveChildMessage:
    """A bounded host-claimed message, not an AU admission decision."""

    binding: ActiveChildBinding
    message_id: str
    event_id: str
    content: str


class ActiveChildInputPort(Protocol):
    """Host-owned ordered admission, duplicate control and durable receipts.

    Receipt acknowledges insertion into this live run's volatile history, not
    model consumption. The host must retain uncertainty on a crash or failed
    receipt, and its context manager must settle undelivered inputs on exit.
    """

    binding: ActiveChildBinding

    async def take_ready(self) -> tuple[ActiveChildMessage, ...]:
        """Claim an ordered batch after revalidating admission and lifecycle.

        The host never returns a claimed message twice for this live run.
        """
        ...

    async def report_applied(self, message: ActiveChildMessage) -> None:
        """Durably acknowledge one message; failures leave host outcome uncertain."""
        ...


ActiveChildInputFactory = Callable[
    [Any], contextlib.AbstractAsyncContextManager[ActiveChildInputPort | None]
]


HarnessProbeProvider = Callable[..., Awaitable[Mapping[str, Any]]]
"""Host admission and execution of one materialized probe; not measurement proof."""

HarnessCycleProvider = Callable[..., Any]
"""``(request, plan, *, task_class, graph, config, root, mode) ->
CycleOutcome`` (or an awaitable of it): the host drives one
harness-evolution tick per task through the served decision and graph
ports; see ``meristem.harness.harness_cycle``."""


def clean_tool_name(prefix: str, server_name: str, original_tool_name: str) -> str:
    """The public name arbora serves a fleet tool under.

    Strips redundant server/module prefixes from the raw tool name and keeps the
    namespaced result within the 44-character budget (so a client-prefixed name
    stays <= 64 characters).
    """
    if server_name.startswith("systems-manager-mcp-"):
        base_server = "systems-manager-mcp"
    elif server_name.startswith("container-manager-mcp-"):
        base_server = "container-manager-mcp"
    else:
        base_server = server_name
    clean_server = base_server.replace("-", "_").lower()
    strips = [
        f"{clean_server}_mcp_",
        f"{clean_server}_",
        f"{prefix}_mcp_",
        f"{prefix}_",
    ]
    if base_server.endswith("-mcp"):
        mod_server = base_server[:-4].replace("-", "_").lower()
        strips.extend((f"{mod_server}_mcp_", f"{mod_server}_"))
    cleaned = original_tool_name
    for strip in strips:
        if cleaned.startswith(strip):
            cleaned = cleaned[len(strip) :]
            break
    candidate = f"{prefix}__{cleaned}"
    if len(candidate) > 44:
        budget = 44 - len(prefix) - 2
        candidate = f"{prefix}__{cleaned[:budget].strip('_')}"
    return candidate


class ScaffoldPublisher(Protocol):
    """Host-owned publication of an actual run-local scaffold revision."""

    async def publish(self, revision: int, items: tuple[PlanItem, ...]) -> None: ...


ScaffoldPublicationFactory = Callable[
    [Any], contextlib.AbstractAsyncContextManager[ScaffoldPublisher]
]
OptionalScaffoldPublicationFactory = Callable[
    [Any], contextlib.AbstractAsyncContextManager[ScaffoldPublisher | None]
]


class _ScopedPublisher:
    def __init__(self, publisher: ScaffoldPublisher) -> None:
        self.publisher = publisher
        self.active = True

    async def publish(self, revision: int, items: tuple[PlanItem, ...]) -> None:
        if not self.active:
            raise RuntimeError("scaffold publication scope is closed")
        try:
            await self.publisher.publish(revision, items)
        except Exception:
            raise RuntimeError("scaffold publication failed") from None


RunHistoryProvider = Callable[[Any], Awaitable[str | None]]


@dataclass(frozen=True, slots=True)
class EcosystemBrief:
    """What the host tells every run about the systems around it.

    ``text`` holds the host's own words only: it stands with the instructions. ``record``
    says which brief it was, for the event of the run.
    """

    text: str
    record: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class EcosystemLook:
    """What the host looked up for one request before the first model request.

    ``text`` is data of others and never stands with the instructions. ``toolsets`` are
    the tools that fit, each with its own schema. ``record`` holds ids and titles only.
    """

    text: str
    record: Mapping[str, Any] = field(default_factory=dict)
    toolsets: tuple[Any, ...] = ()


@dataclass(frozen=True, slots=True)
class Recollection:
    """What is remembered for one request; ``record`` holds ids and titles only."""

    text: str
    record: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class RunEnding:
    """How a run ended, for what may be remembered of it."""

    status: str
    output: str
    #: The tool steps of the run by name, digest, outcome and time; never an answer.
    tools: tuple[Mapping[str, Any], ...] = ()


#: Each gets the run request. ``None`` says that this run has none, and that is no fault.
EcosystemBriefProvider = Callable[[Any], Awaitable[EcosystemBrief | None]]
EcosystemLookProvider = Callable[[Any], Awaitable[EcosystemLook | None]]


class PartUnavailable(RuntimeError):
    """A port of the opening could not read its source, and nothing was changed.

    The run goes on without the part (MERISTEM-HARNESS-CYCLE-R107.2). ``reason`` is the
    code of the host. Any other fault without a listed code ends the run.
    """

    code = "PART_UNAVAILABLE"

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


class PartRefused(RuntimeError):
    """The person or the agent may not read this part; ``reason`` is the code."""

    code = "PART_REFUSED"

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


#: What a call does, by its tool and the arguments that are sent.
CallEffect = Callable[
    [str, Mapping[str, Any]], Awaitable[Literal["read", "change", "single"] | None]
]


class CallParked(RuntimeError):
    """A call inside of a program waited for a person longer than the host lets it.

    A tool of the host raises it. The run ends its work with ``run_parked`` and without an
    end of its own; ``reference`` names the open question. The host starts the same run
    again from its checkpoint when the question is answered (MERISTEM-RUN-R037.3).
    """

    code = "CALL_PARKED"

    def __init__(self, reference: str) -> None:
        self.reference = reference
        super().__init__(reference)


@dataclass(frozen=True, slots=True)
class CutOffCall:
    """A call of a program that was cut off before the end of the call was noted."""

    run_id: str
    #: The call of the program and the number in it; with the run it names one effect.
    call_id: str
    tool: str
    arguments: Mapping[str, Any]
    #: The call waited for a person when the run stopped, so it was not sent.
    waited: bool = False


@dataclass(frozen=True, slots=True)
class CutOffEnd:
    """What became of such a call, by the records of the host."""

    state: Literal["done", "failed", "refused", "unclear", "unsent", "waits"]
    result: Any = None
    #: The open question of a call that still waits.
    reference: str = ""


class CutOffCalls(Protocol):
    """Says what became of a call, and sends one that waited once after the yes."""

    async def __call__(self, call: CutOffCall) -> CutOffEnd: ...


class RunAlternatives(Protocol):
    """What the host declares for its runs, and where it counts what they went without."""

    def declared(self) -> Sequence[Alternative]:
        """The alternatives of the operator, beside those of the harness."""
        ...

    def withdrawn(self) -> Collection[str]:
        """The ids that the operator took back; asked at each use."""
        ...

    def fault_kinds(self) -> Mapping[str, str]:
        """The codes of the host with their kinds."""
        ...

    def counted(self, entry: Mapping[str, Any]) -> None:
        """Count one taken way or one lost record for the health of the host."""
        ...


class RunMemory(Protocol):
    """The memory of the person; the host asks the rights at each call and stores it."""

    async def recall(self, request: Any) -> Recollection | None: ...

    async def keep(self, request: Any, ending: RunEnding) -> Mapping[str, Any]:
        """Remember what may be remembered; answers with ids and titles only."""
        ...


@dataclass(frozen=True, slots=True)
class CompletedChildBinding:
    """Host-authorized identity of a completed child's selected history."""

    child_id: str
    conversation_id: str
    predecessor_run_id: str
    history_revision: str


@dataclass(frozen=True, slots=True)
class RunCheckpointSelection:
    """One host-authorized read, not caller-supplied execution authority.

    The host binds run, caller and conversation to one consistent native read.
    Both fields are required: None means absent, not unavailable or unchecked.
    Completed history uses the existing version-one text envelope. Current-run
    content is opaque until the harness can restore it without replaying effects.
    """

    run_id: str
    current_run_checkpoint: str | None
    completed_history: str | None
    version: int = 1
    completed_child: CompletedChildBinding | None = None


RunCheckpointProvider = Callable[[Any], Awaitable[RunCheckpointSelection]]


class RunCheckpointPort(Protocol):
    """One host-owned checkpoint transaction for an admitted run.

    The harness only serializes and validates the bounded checkpoint payload.
    The host owns the durable snapshot, revision CAS and admission fencing.
    """

    admission_identity: str

    async def restore(self) -> str | None: ...

    async def save(self, content: str) -> None: ...


RunCheckpointStore = Callable[
    [Any, Any], contextlib.AbstractAsyncContextManager[RunCheckpointPort | None]
]


@dataclass
class HostPorts:
    """The providers one host binds for the runs it starts.

    arbora builds this once at its composition root and sets it on every
    ``RunRequest``; each field is ``None`` until the host binds it, and an
    unbound binding port fails closed while an unbound read port reports the
    empty answer.
    """

    native: NativeToolsetProvider | None = None
    fleet: Callable[[], Mapping[str, FleetServer]] | None = None
    keepalive: Callable[[], contextlib.AbstractAsyncContextManager[None]] | None = None
    remote: RemoteToolsetProvider | None = None
    tool_client: ToolClientFactory | None = None
    credentials: OutboundCredentialProvider | None = None
    identity: DelegatedIdentityProvider | None = None
    decide: RunDecisionProvider | None = None
    caller: ToolCaller | None = None
    decision: DecisionPort | None = None
    confirm: PlanConfirmer | None = None
    summary_provider: SummaryProvider | None = None
    study_content: StudyContentReader | None = None
    run_trace: RunTraceSink | None = None
    technique_measure: TechniqueMeasure | None = None
    sandbox_processes: SandboxProcessProvider | None = None
    liveness_wait: LivenessWait | None = None
    approval: ApprovalWaiter | None = None
    #: Runs a step of a received plan as an agent of its own.
    agent_steps: AgentStepRunner | None = None
    #: Holds a paused run before it starts a step of its plan.
    step_gate: StepGate | None = None
    #: The pool of closed workers for programs; it lives as long as the host.
    program_workers: Any = None
    #: What a call does, by its tool and arguments: it reads, it changes something, or it
    #: is one that the host asks a person about each time. ``None`` is not known.
    call_effect: CallEffect | None = None
    #: Asks when a program is at its bound of changes: program, tool, sent so far.
    more_changes: Callable[[str, str, int], Awaitable[int]] | None = None
    #: Asked for each call without a noted end when a run goes on after a restart.
    cut_off_calls: CutOffCalls | None = None
    models: ModelProvider | None = None
    #: The host's block around each tool; a run started in it names the tool as its outer.
    tool_scope: Callable[[Any], contextlib.AbstractContextManager[Any]] | None = None
    events: RunEventSink | None = None
    durable_run_events: DurableRunEventFactory | None = None
    active_child_input: ActiveChildInputFactory | None = None
    cycle: HarnessCycleProvider | None = None
    probe: HarnessProbeProvider | None = None
    scaffold_publication: OptionalScaffoldPublicationFactory | None = None
    run_history: RunHistoryProvider | None = None
    ecosystem_brief: EcosystemBriefProvider | None = None
    ecosystem_look: EcosystemLookProvider | None = None
    run_memory: RunMemory | None = None
    #: The declared second ways of the host (MERISTEM-RUN-R040).
    alternatives: RunAlternatives | None = None
    run_checkpoints: RunCheckpointProvider | None = None
    checkpoint_store: RunCheckpointStore | None = None
    engine_decision: EngineDecisionPort | None = None
    media_resolver: Callable[[str], Awaitable[bytes | None]] | None = None
    #: run_id -> the run's ``ChangesetSubmitter`` (meristem.harness.changeset_loop).
    changeset_submitter: Callable[[str], Any | None] | None = None
    #: run_id -> the run's ``SandboxGateRunner`` (meristem.harness.changeset_loop).
    gate_runner: Callable[[str], Any | None] | None = None

    def harness_probe_provider(self) -> HarnessProbeProvider | None:
        """Return the host probe executor; absence cannot authorize execution."""
        return self.probe

    def run_decision_provider(self) -> RunDecisionProvider | None:
        """The host's run-plan provider, or ``None`` (the harness then uses defaults)."""
        return self.decide

    def tool_caller(self) -> ToolCaller | None:
        """Return the host-bound dependency caller, or ``None`` without a host."""
        return self.caller

    def decision_port(self) -> DecisionPort | None:
        """The host-bound control-step decision port, or ``None`` without a host."""
        return self.decision

    def approval_waiter(self) -> ApprovalWaiter | None:
        """The host-bound approval waiter, or ``None`` without a host."""
        return self.approval

    def agent_step_runner(self) -> AgentStepRunner | None:
        """The host-bound start of an agent for one step, or ``None`` without a host."""
        return self.agent_steps

    def engine_decision_port(self) -> EngineDecisionPort | None:
        """The host-bound engine decision port, or ``None`` without a host.

        A consumer without a bound port refuses
        ``engine_decision_unavailable``; no local decision replaces it.
        """
        return self.engine_decision

    async def engine_read(
        self, method: str, params: Mapping[str, Any], *, run_ref: str
    ) -> EngineAnswer:
        """One served engine read through the read allowlist.

        The harness holds no client and no transport: an unbound port
        refuses ``engine_decision_unavailable`` and a method outside
        :data:`ENGINE_READ_METHODS` refuses ``engine_method_forbidden``.
        """
        port = self.engine_decision_port()
        if port is None:
            raise EngineDecisionRefused("engine_decision_unavailable")
        if method not in ENGINE_READ_METHODS:
            raise EngineDecisionRefused("engine_method_forbidden", method=method)
        return await port.read(method, params, run_ref=run_ref)

    async def engine_write(
        self, method: str, params: Mapping[str, Any], *, run_ref: str
    ) -> EngineAnswer:
        """One served engine write through the write allowlist.

        The harness holds no client and no transport: an unbound port
        refuses ``engine_decision_unavailable`` and a method outside
        :data:`ENGINE_WRITE_METHODS` refuses ``engine_method_forbidden``.
        """
        port = self.engine_decision_port()
        if port is None:
            raise EngineDecisionRefused("engine_decision_unavailable")
        if method not in ENGINE_WRITE_METHODS:
            raise EngineDecisionRefused("engine_method_forbidden", method=method)
        return await port.write(method, params, run_ref=run_ref)

    def harness_cycle_provider(self) -> HarnessCycleProvider | None:
        """The host's cycle driver, or ``None`` (the tick then fails closed)."""
        return self.cycle

    def resolve_model(self, model_id: str) -> Any:
        """The host-built model for ``model_id``.

        Without a host provider the id passes through unchanged, so pydantic-ai
        resolves it itself (``"provider:name"`` ids need that provider's extra).
        """
        return model_id if self.models is None else self.models(model_id)

    def emit_run_event(self, event: Mapping[str, Any]) -> None:
        """Send one run event to the host sink; a no-op without a host."""
        if self.events is not None:
            self.events(event)

    @contextlib.asynccontextmanager
    async def active_child_input_scope(
        self, request: Any
    ) -> AsyncIterator[ActiveChildInputPort | None]:
        """Open one optional host-owned child input binding."""
        factory = self.active_child_input
        if factory is None:
            yield None
            return
        async with factory(request) as port:
            yield port

    @contextlib.asynccontextmanager
    async def durable_run_event_scope(
        self, request: Any
    ) -> AsyncIterator[DurableRunEventPublisher | None]:
        """Open the optional host-owned durable event port for one run."""
        factory = self.durable_run_events
        if factory is None:
            yield None
            return
        async with factory(request) as publisher:
            yield publisher

    @contextlib.asynccontextmanager
    async def authority_keepalive_scope(self) -> AsyncIterator[None]:
        """Hold the host's lease keepalive open; a no-op without a host."""
        if self.keepalive is None:
            yield
            return
        async with self.keepalive():
            yield

    def native_tool_names(self) -> frozenset[str]:
        """Names of the host's served operations available for native binding."""
        if self.native is None:
            return frozenset()
        return frozenset(str(name) for name in self.native.available_tools())

    def build_native_toolset(self, tool_names: list[str], *, toolset_id: str) -> Any:
        """Bind ``tool_names`` from the host; fail closed when no host is attached."""
        if self.native is None:
            raise RuntimeError(
                "native arbora toolset requires the arbora host to register a provider"
            )
        return self.native.build_toolset(list(tool_names), toolset_id)

    def build_url_toolset(
        self, url: str, *, toolset_id: str | None = None, timeout: float = 60.0
    ) -> Any:
        """The host-built client toolset for ``url``; fail closed without a host."""
        if self.remote is None:
            raise RuntimeError(
                "remote toolsets require the arbora host to register a provider"
            )
        return self.remote.build_url_toolset(str(url), toolset_id, float(timeout))

    def load_config_toolsets(self, config_path: str | Path) -> list[Any]:
        """The toolsets a client configuration file declares; fail closed without a host."""
        if self.remote is None:
            raise RuntimeError(
                "configured toolsets require the arbora host to register a provider"
            )
        return list(self.remote.load_config_toolsets(Path(config_path)))

    def open_tool_client(
        self, target: Any, *, timeout: float | None = None
    ) -> contextlib.AbstractAsyncContextManager[ToolClient]:
        """Open one host-provided tool client session; fail closed without a host."""
        if self.tool_client is None:
            raise RuntimeError(
                "tool client sessions require the arbora host to register a factory"
            )
        return self.tool_client(target, timeout=timeout)

    def outbound_auth(self) -> Any:
        """The host's refresh-capable outbound auth (``None`` without a host)."""
        return None if self.credentials is None else self.credentials.auth()

    def outbound_auth_header(self) -> dict[str, str]:
        """The host's current outbound ``Authorization`` header (empty without one)."""
        return {} if self.credentials is None else dict(self.credentials.header())

    def outbound_auth_status(self) -> dict[str, object]:
        """The host's outbound-credential configuration status."""
        if self.credentials is None:
            return {
                "mode": "host-unbound",
                "ready": False,
                "problems": ["no arbora host credential provider is registered"],
                "warnings": [],
            }
        return dict(self.credentials.status())

    def refresh_outbound_credentials(self) -> None:
        """Force the host to rotate its outbound bearer; fail closed without one."""
        if self.credentials is None:
            raise RuntimeError("outbound credential renewal requires the arbora host")
        self.credentials.refresh()

    def current_user_token(self) -> str | None:
        """The caller's user token as the host resolved it (``None`` without one)."""
        return None if self.identity is None else self.identity.user_token()

    def exchange_token_for_agent(self, label: str) -> str | None:
        """On-behalf-of exchange for ``label`` via the host (``None`` without one)."""
        if self.identity is None:
            return None
        return self.identity.exchange_for_agent(label)

    def fleet_catalog(self) -> dict[str, FleetServer]:
        """The host's ``{server_name: FleetServer}`` map (empty without a host)."""
        if self.fleet is None:
            return {}
        return {
            name.strip(): server
            for name, server in dict(self.fleet()).items()
            if isinstance(name, str)
            and name.strip()
            and isinstance(server, FleetServer)
        }

    @contextlib.asynccontextmanager
    async def scaffold_publication_scope(
        self, request: Any, state: PlanState | None
    ) -> AsyncIterator[ScaffoldPublisher | None]:
        """Publish actual state through a host binding, never a local read registry.

        The host owns verified identity, lease fencing, expiry and wire mapping.
        Missing providers make no availability claim. Failures may follow an external
        write; the accepted local revision is never rolled back.
        """
        factory = self.scaffold_publication
        if state is None or factory is None:
            yield None
            return
        try:
            scope = factory(request)
            bound = await scope.__aenter__()
            publisher = _ScopedPublisher(bound) if bound is not None else None
        except Exception:
            raise RuntimeError("scaffold publication binding failed") from None
        failure: BaseException | None = None
        try:
            if publisher is not None:
                await publisher.publish(*state.read_versioned())
            yield publisher
        except BaseException as exc:
            failure = exc
            raise
        finally:
            if publisher is not None:
                publisher.active = False
            try:
                await scope.__aexit__(
                    type(failure) if failure is not None else None,
                    failure,
                    failure.__traceback__ if failure is not None else None,
                )
            except Exception:
                if failure is None:
                    raise RuntimeError("scaffold publication close failed") from None

    def run_checkpoint_bound(self) -> bool:
        """Whether the host binds ``checkpoint_store``, which restores a current run."""
        return self.checkpoint_store is not None

    @contextlib.asynccontextmanager
    async def run_checkpoint_scope(
        self, request: Any, plan: Any
    ) -> AsyncIterator[RunCheckpointPort | None]:
        """Open the optional host checkpoint transaction for one admitted run."""
        factory = self.checkpoint_store
        if factory is None:
            yield None
            return
        async with factory(request, plan) as checkpoint:
            yield checkpoint


@dataclass(frozen=True, slots=True)
class EnvironmentDeclaration:
    """One environment name the harness reads, declared without its value."""

    name: str
    component: str
    type: Literal["string", "int", "bool", "secret_reference", "enum"]
    required_when: str | None
    default: str | None
    sensitive: bool
    call_sites: tuple[str, ...]
    source_revision: str = ""
    schema_version: int = 1


_PATHS = "meristem/core/paths.py"
#: Every environment name the package reads, with the one module that reads it.
#: The census test fails when a read appears that this list does not name.
_ENVIRONMENT_READS: tuple[tuple[str, str], ...] = (
    ("ARBORA_CACHE_DIR", _PATHS),
    ("ARBORA_CONFIG_DIR", _PATHS),
    ("ARBORA_DATA_DIR", _PATHS),
    ("ARBORA_LOG_DIR", _PATHS),
    ("ARBORA_MEMORY_DIR", _PATHS),
    ("ARBORA_PROMPTS_DIR", _PATHS),
    ("ARBORA_SKILLS_DIR", _PATHS),
    ("XDG_CONFIG_HOME", _PATHS),
)
#: The one path that forwards the inherited environment to a child process.
#: It reads no name of its own, so no declaration can name what it passes on.
INHERITED_ENVIRONMENT_FORWARDERS: tuple[str, ...] = (
    "meristem/runtime/docker_workspace.py",
    "meristem/runtime/local_workspace.py",
)


def environment_declarations(
    source_revision: str = "",
) -> tuple[EnvironmentDeclaration, ...]:
    """The harness's environment reads, sorted by name; no live value is read.

    The host (arbora) composes this list with the SDK's and adds none.
    """
    return tuple(
        EnvironmentDeclaration(
            name=name,
            component="meristem",
            type="string",
            required_when=None,
            default=None,
            sensitive=False,
            call_sites=(site,),
            source_revision=source_revision,
        )
        for name, site in sorted(_ENVIRONMENT_READS)
    )
