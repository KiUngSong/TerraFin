from threading import Lock

from fastapi import APIRouter, Body, Header, HTTPException, Query

from TerraFin.agent.contracts.conversation import (
    is_internal_only_message,
    iter_tool_result_blocks,
    iter_tool_use_blocks,
)
from TerraFin.agent.contracts.conversation_state import RUNTIME_MODEL_METADATA_KEY
from TerraFin.agent.contracts.definitions import is_internal_agent_definition
from TerraFin.agent.memory import AgentMemoryDisabledError, agent_memory_enabled
from TerraFin.agent.models import (
    CalendarResponse,
    CompanyInfoResponse,
    ConsensusResponse,
    EarningsResponse,
    EconomicResponse,
    EtfProfileResponse,
    FinancialStatementResponse,
    HostedAgentCatalogResponse,
    HostedAgentDefinitionResponse,
    HostedAgentMessageRequest,
    HostedAgentRunResponse,
    HostedAgentSessionCreateRequest,
    HostedAgentSessionDeleteResponse,
    HostedAgentSessionListResponse,
    HostedAgentSessionResponse,
    HostedAgentSessionSummaryResponse,
    HostedApprovalDecisionRequest,
    HostedApprovalListResponse,
    HostedApprovalResponse,
    HostedArtifactResponse,
    HostedCapabilityCallResponse,
    HostedConversationMessageResponse,
    HostedPermissionAuditResponse,
    HostedRuntimeModelResponse,
    HostedSessionPolicyResponse,
    HostedTaskListResponse,
    HostedTaskResponse,
    HostedTaskSummaryResponse,
    HostedToolDefinitionResponse,
    HostedToolInvocationResponse,
    HostedTurnInterruptResponse,
    HostedViewContextResponse,
    HostedViewContextUpdateRequest,
    IndicatorSearchResponse,
    IndicatorsResponse,
    LPPLAnalysisResponse,
    MacroFocusResponse,
    MarketDataResponse,
    MarketSnapshotResponse,
    NewsResponse,
    PatternScanResponse,
    PatternsResponse,
    PortfolioResponse,
    ResolveResponse,
)
from TerraFin.agent.models.providers.openai import TerraFinOpenAIConfigError, TerraFinOpenAIResponseError
from TerraFin.agent.models.runtime import TerraFinModelConfigError, TerraFinModelResponseError
from TerraFin.agent.runtime import TerraFinArtifact, TerraFinCapabilityCall, TerraFinTaskRecord, inflight
from TerraFin.agent.runtime.hosted import (
    TerraFinAgentApprovalRequiredError,
    TerraFinAgentPolicyError,
    TerraFinAgentSessionConflictError,
)
from TerraFin.agent.runtime.loop import TerraFinConversationMessage, TerraFinHostedRunResult
from TerraFin.agent.service import TerraFinAgentService
from TerraFin.agent.service.hosted import get_hosted_agent_loop, hosted_tasks_running
from TerraFin.agent.storage.session_store import (
    TerraFinHostedApprovalRequest,
    TerraFinHostedPermissionEvent,
    TerraFinHostedSessionRecord,
    TerraFinHostedViewContextRecord,
)
from TerraFin.agent.tools import TerraFinToolDefinition, TerraFinToolInvocationResult
from TerraFin.data import (
    DartConfigurationError,
    DartError,
    SecEdgarConfigurationError,
    SecEdgarUnavailableError,
)
from TerraFin.interface.core.errors import AppRuntimeError


AGENT_API_PREFIX = "/agent/api"


def _raise_if_internal_agent_name(loop, agent_name: str) -> None:
    definition = loop.runtime.get_agent_definition(agent_name)
    if is_internal_agent_definition(definition):
        raise AppRuntimeError(
            "The requested hosted agent is internal-only.",
            code="hosted_agent_not_found",
            status_code=404,
        )


def _get_public_session_record(loop, session_id: str) -> TerraFinHostedSessionRecord:
    try:
        return loop.runtime.get_public_session_record(session_id)
    except KeyError as exc:
        raise AppRuntimeError(
            "The requested hosted session was not found.",
            code="hosted_session_not_found",
            status_code=404,
        ) from exc


def _message_response(message: TerraFinConversationMessage) -> HostedConversationMessageResponse:
    return HostedConversationMessageResponse(
        role=message.role,
        content=message.content,
        createdAt=message.created_at.isoformat(),
        name=message.name,
        toolCallId=message.tool_call_id,
        metadata=dict(message.metadata),
    )


def _tool_response(tool: TerraFinToolDefinition) -> HostedToolDefinitionResponse:
    return HostedToolDefinitionResponse(
        name=tool.name,
        capabilityName=tool.capability_name,
        description=tool.description,
        executionMode=tool.execution_mode,
        sideEffecting=tool.side_effecting,
        inputSchema=dict(tool.input_schema),
        metadata=dict(tool.metadata),
    )


def _artifact_response(artifact: TerraFinArtifact) -> HostedArtifactResponse:
    return HostedArtifactResponse(
        artifactId=artifact.artifact_id,
        kind=artifact.kind,
        title=artifact.title,
        capabilityName=artifact.capability_name,
        createdAt=artifact.created_at.isoformat(),
        payload=dict(artifact.payload),
    )


def _capability_call_response(call: TerraFinCapabilityCall) -> HostedCapabilityCallResponse:
    return HostedCapabilityCallResponse(
        capabilityName=call.capability_name,
        calledAt=call.called_at.isoformat(),
        inputs=dict(call.inputs),
        outputKeys=list(call.output_keys),
        focusItems=list(call.focus_items),
        artifactIds=list(call.artifact_ids),
    )


def _audit_response(event: TerraFinHostedPermissionEvent) -> HostedPermissionAuditResponse:
    return HostedPermissionAuditResponse(
        eventId=event.event_id,
        createdAt=event.created_at.isoformat(),
        action=event.action,
        capabilityName=event.capability_name,
        toolName=event.tool_name,
        sideEffecting=event.side_effecting,
        outcome=event.outcome,
        reason=event.reason,
        metadata=dict(event.metadata),
    )


def _approval_response(approval: TerraFinHostedApprovalRequest) -> HostedApprovalResponse:
    return HostedApprovalResponse(
        approvalId=approval.approval_id,
        createdAt=approval.created_at.isoformat(),
        updatedAt=approval.updated_at.isoformat(),
        resolvedAt=None if approval.resolved_at is None else approval.resolved_at.isoformat(),
        sessionId=approval.session_id,
        agentName=approval.agent_name,
        action=approval.action,
        capabilityName=approval.capability_name,
        toolName=approval.tool_name,
        sideEffecting=approval.side_effecting,
        status=approval.status,
        reason=approval.reason,
        inputPayload=dict(approval.input_payload),
        decisionNote=approval.decision_note,
        metadata=dict(approval.metadata),
    )


def _view_context_response(record: TerraFinHostedViewContextRecord) -> HostedViewContextResponse:
    return HostedViewContextResponse(
        contextId=record.context_id,
        createdAt=record.created_at.isoformat(),
        updatedAt=record.updated_at.isoformat(),
        route=record.route,
        pageType=record.page_type,
        title=record.title,
        summary=record.summary,
        selection=dict(record.selection),
        entities=[dict(entity) for entity in record.entities],
        metadata=dict(record.metadata),
    )


def _task_response(task: TerraFinTaskRecord) -> HostedTaskResponse:
    return HostedTaskResponse(
        taskId=task.task_id,
        capabilityName=task.capability_name,
        status=task.status,
        description=task.description,
        sessionId=task.session_id,
        createdAt=task.created_at.isoformat(),
        startedAt=None if task.started_at is None else task.started_at.isoformat(),
        completedAt=None if task.completed_at is None else task.completed_at.isoformat(),
        inputPayload=dict(task.input_payload),
        progress=dict(task.progress),
        result=None if task.result is None else dict(task.result),
        error=task.error,
    )


def _runtime_model_response(payload: object) -> HostedRuntimeModelResponse | None:
    if hasattr(payload, "to_payload"):
        payload = payload.to_payload()
    if not isinstance(payload, dict):
        return None
    model_ref = str(payload.get("modelRef") or "").strip()
    provider_id = str(payload.get("providerId") or "").strip()
    provider_label = str(payload.get("providerLabel") or "").strip()
    model_id = str(payload.get("modelId") or "").strip()
    if not model_ref or not provider_id or not provider_label or not model_id:
        return None
    return HostedRuntimeModelResponse(
        modelRef=model_ref,
        providerId=provider_id,
        providerLabel=provider_label,
        modelId=model_id,
        metadata=dict(payload.get("metadata", {})),
    )


def _message_preview(content: str, *, limit: int = 96) -> str:
    compact = " ".join(content.split())
    if len(compact) <= limit:
        return compact
    return f"{compact[: limit - 1].rstrip()}…"


def _list_summary_response(summary) -> HostedAgentSessionSummaryResponse:
    return HostedAgentSessionSummaryResponse(
        sessionId=summary.session_id,
        agentName=summary.agent_name,
        createdAt=summary.created_at.isoformat(),
        updatedAt=summary.updated_at.isoformat(),
        lastAccessedAt=summary.last_accessed_at.isoformat(),
        runtimeModel=_runtime_model_response(summary.runtime_model),
        title=summary.title,
        lastMessagePreview=summary.last_message_preview,
        lastMessageAt=None if summary.last_message_at is None else summary.last_message_at.isoformat(),
        messageCount=summary.message_count,
        pendingTaskCount=summary.pending_task_count,
    )


def _resolve_model_client_runtime_model(
    loop: object, *, session: object | None = None
) -> HostedRuntimeModelResponse | None:
    describe = getattr(getattr(loop, "model_client", None), "describe_runtime_model", None)
    if not callable(describe):
        return None
    try:
        payload = describe(session=session)
    except TypeError:
        payload = describe()
    return _runtime_model_response(payload)


def _resolve_model_client_runtime_status(
    loop: object,
    *,
    session: object | None = None,
) -> tuple[HostedRuntimeModelResponse | None, bool, str | None]:
    describe = getattr(getattr(loop, "model_client", None), "describe_runtime_status", None)
    if callable(describe):
        try:
            payload = describe(session=session)
        except TypeError:
            payload = describe()
        runtime_model = _runtime_model_response((payload or {}).get("runtimeModel"))
        configured = bool((payload or {}).get("configured", False))
        message = (payload or {}).get("message")
        return runtime_model, configured, None if message is None else str(message)
    runtime_model = _resolve_model_client_runtime_model(loop, session=session)
    return runtime_model, runtime_model is not None, None


def _raise_if_hosted_runtime_unavailable(loop: object, *, session: object | None = None) -> None:
    _runtime_model, configured, setup_message = _resolve_model_client_runtime_status(loop, session=session)
    if configured:
        return
    raise AppRuntimeError(
        setup_message or "A hosted model provider must be configured before TerraFin Agent can run.",
        code="hosted_agent_not_configured",
        status_code=503,
        details={"feature": "hosted_agent_runtime"},
    )


# One writer per turn, across processes: the uvicorn guard stops a second HTTP
# worker but not a second *writer*, and the in-process CLI transport is one. The
# claim has to be held by the OS, not by this module's memory.
#
# A value may be None — the turn proceeded because locking was unavailable — but
# the entry must still exist, or `turnInFlight` reads false for a live turn.
# The one 409 from this route that proves the message was never appended.
# Shared with the client, which must not infer that from the status code.
TURN_IN_FLIGHT_ERROR_CODE = "hosted_agent_turn_in_flight"

_IN_FLIGHT_HANDLES: dict[str, int | None] = {}
_IN_FLIGHT_LOCK = Lock()


def _claim_turn(session_id: str) -> bool:
    with _IN_FLIGHT_LOCK:
        if session_id in _IN_FLIGHT_HANDLES:
            return False
        handle, state = inflight.claim_or_unavailable(session_id)
        if state == inflight.CONTENDED:
            return False  # another process is genuinely running this turn
        # Recorded even when handle is None (locking unavailable): the turn is
        # running, so turnInFlight must say so, and this also keeps the
        # same-process 409 working when the flock cannot.
        _IN_FLIGHT_HANDLES[session_id] = handle
        return True


def _mark_turn_finished(session_id: str) -> None:
    with _IN_FLIGHT_LOCK:
        handle = _IN_FLIGHT_HANDLES.pop(session_id, None)
    inflight.release(handle)


# The transcript stamp this process last read, per session.
#
# Keyed on the store's `updated_at`, not on a lock observation: the lock says
# only "a turn is running right now", which misses a foreign turn that starts
# and finishes between two 5s polls.
_TRANSCRIPT_SEEN: dict[str, str] = {}


def _turn_state(session_id: str) -> str:
    """One liveness verdict per response, shared by both fields it decides.

    `turnInFlight` and `turnUnfinished` answer the same question, so two probes
    could contradict each other — and the client reads that pair as a death. A
    local entry outranks the lock: the turn is running here even when locking
    was unavailable.
    """
    with _IN_FLIGHT_LOCK:
        if session_id in _IN_FLIGHT_HANDLES:
            return inflight.CONTENDED
    return inflight.liveness(session_id)


def _turn_in_flight(session_id: str) -> bool:
    """True while some process is running a turn for the session.

    UNKNOWN reads false: locking is unavailable, and reporting a turn in flight
    forever would disable every exit in the client's poller.
    """
    return _turn_state(session_id) == inflight.CONTENDED


def _answered_call_ids(messages: tuple) -> set[str]:
    answered: set[str] = set()
    for message in messages:
        for block in iter_tool_result_blocks(message):
            call_id = str((block.payload or {}).get("callId") or "").strip()
            if call_id:
                answered.add(call_id)
        call_id = str(getattr(message, "tool_call_id", "") or "").strip()
        if call_id and message.role == "tool":
            answered.add(call_id)
    return answered


def _running_tool_calls(messages: tuple) -> list[dict]:
    """The newest turn's tool calls that have no result yet, oldest first.

    Labels only, never liveness: an abandoned call is durable and never answered,
    so the walk stops at the turn's user message and the caller serves the list
    only while a turn is in flight.
    """
    answered = _answered_call_ids(messages)
    running: list[dict] = []
    for message in reversed(messages):
        for block in reversed(iter_tool_use_blocks(message)):
            payload = block.payload or {}
            call_id = str(payload.get("callId") or "").strip()
            if not call_id or call_id in answered:
                continue
            ticker = (payload.get("arguments") or {}).get("ticker")
            running.append(
                {
                    "callId": call_id,
                    "toolName": str(payload.get("toolName") or ""),
                    "startedAt": message.created_at.isoformat(),
                    "ticker": ticker if isinstance(ticker, str) and ticker.strip() else None,
                }
            )
        if message.role == "user" and not is_internal_only_message(message):
            break
    running.reverse()
    return running


def _turn_unfinished(messages: tuple) -> str | None:
    """How the newest turn died, or None if it produced an answer.

    Three deaths needing different advice: "mid-tool" left a call without its
    result, "mid-turn" gathered data and stopped, "no-answer" stopped before
    anything. Only this can tell them apart — the carrier that separates them is
    internal-only and filtered from the served messages.

    Terminal-state discriminator, not liveness: read only when no turn is in
    flight. The distinguisher is order — walking back, assistant content reached
    before any tool_use is the answer; after one it is a preamble.

    Takes messages, never a conversation. Accepting both let a caller pass a
    live conversation with a stale snapshot and get a verdict about the wrong
    transcript.
    """
    if not messages:
        return None
    answered = _answered_call_ids(messages)

    saw_tool_use = False
    for message in reversed(messages):
        requested = {
            call_id
            for block in iter_tool_use_blocks(message)
            if (call_id := str((block.payload or {}).get("callId") or "").strip())
        }
        if requested:
            # Must precede the internal-only skip below: the carrier is
            # content="" with internalOnly=True (loop.py:443-455).
            if requested - answered:
                return "mid-tool"
            saw_tool_use = True
            continue
        if is_internal_only_message(message):
            continue
        if message.role == "assistant" and str(getattr(message, "content", "") or "").strip():
            # Content after a tool_use is a preamble, not an answer.
            return "mid-turn" if saw_tool_use else None
        if message.role == "user":
            # Reached the turn boundary with no answer at all.
            return "mid-turn" if saw_tool_use else "no-answer"
    return None


def _transcript_stamp(loop: object, session_id: str) -> str | None:
    """The store's own `updated_at` for this session, or None if unreadable."""
    store = getattr(getattr(loop, "runtime", None), "transcript_store", None)
    if store is None:
        return None
    try:
        return str(getattr(store.get_session_index(session_id), "updated_at", "") or "")
    except Exception:
        return None


def _forget_transcript_stamp(session_id: str) -> None:
    with _IN_FLIGHT_LOCK:
        _TRANSCRIPT_SEEN.pop(session_id, None)


def _note_transcript_stamp(loop: object, session_id: str) -> None:
    """Record the stamp after this process's own turn.

    Without it every local turn leaves the stamp behind its own append, so the
    next GET reloads the whole transcript from disk for a change it made itself.
    """
    stamp = _transcript_stamp(loop, session_id)
    if stamp is None:
        return
    with _IN_FLIGHT_LOCK:
        _TRANSCRIPT_SEEN[session_id] = stamp


def _drop_stale_conversation(loop: object, session_id: str) -> str | None:
    """Reload from the store when the transcript on disk has moved on.

    `get_conversation` returns a cached object and re-reads only on a miss, so a
    turn run by the other writer is invisible here. Returns the stamp it
    recorded, so the caller can bracket its read against the same value.

    Never while a turn runs here (the loop is mutating that object), and never
    without a transcript store — `get_conversation` would raise and the served
    transcript would come back empty. The compare, the record and the drop are
    one critical section; split, a second GET served the pre-turn transcript
    with `turnInFlight` false and stopped the client's poller for good.
    """
    stamp = _transcript_stamp(loop, session_id)
    if stamp is None:
        return None
    with _IN_FLIGHT_LOCK:
        if session_id in _IN_FLIGHT_HANDLES:
            return stamp
        if _TRANSCRIPT_SEEN.get(session_id) == stamp:
            return stamp
        _TRANSCRIPT_SEEN[session_id] = stamp
        try:
            loop.forget_conversation(session_id)
        except Exception:
            pass
    return stamp


def _reportable_death(session_id: str, *, state: str | None = None, messages: tuple = ()) -> str | None:
    """How the newest turn died, but only when that is knowable.

    The client acts on this by telling the user to resend, so only FREE
    substantiates a death. UNKNOWN means another process may be mid-turn;
    CONTENDED means one demonstrably is.
    """
    if (state if state is not None else _turn_state(session_id)) != inflight.FREE:
        return None
    return _turn_unfinished(messages)


def _conversation_snapshot(conversation: object | None) -> tuple:
    """One read of the transcript, for the verdict and the messages beside it.

    `snapshot()` is a live `tuple(self.messages)` on every call, so taking it
    twice let the two describe different transcripts. A raise propagates:
    swallowing it into `()` made an unreadable transcript look empty, which the
    client answers by replacing the transcript and stopping.
    """
    if conversation is None:
        return ()
    return tuple(conversation.snapshot())


def _session_response(
    record: TerraFinHostedSessionRecord,
    *,
    loop: object | None = None,
    tools: tuple[TerraFinToolDefinition, ...],
) -> HostedAgentSessionResponse:
    turn_state = _turn_state(record.session_id)  # one probe, both fields
    conversation = None
    messages_snapshot: tuple = ()
    if loop is not None:
        # The probe and everything the verdict is derived from must describe one
        # instant. The read below takes ~25 ms cold, and a foreign append inside
        # it yields `{turnInFlight: false, turnUnfinished: ...}` — which the
        # client reads as a death and answers by stopping its poller for good.
        # So bracket the whole read, snapshot included, on the store's stamp.
        # Over-reporting is the safe direction: a local write also moves the
        # stamp, costing one tick of "still working".
        before = _drop_stale_conversation(loop, record.session_id)
        try:
            conversation = loop.get_conversation(record.session_id)
        except Exception:
            conversation = None
        messages_snapshot = _conversation_snapshot(conversation)
        if before is not None and _transcript_stamp(loop, record.session_id) != before:
            turn_state = inflight.CONTENDED
    else:
        conversation = record.conversation
        messages_snapshot = _conversation_snapshot(conversation)
    # One read, for the same reason as the transcript above: three separate
    # `snapshot()` calls in one response could describe three different states.
    session_snapshot = record.context.session.snapshot()
    session_policy = record.context.session.metadata.get("agentPolicy", {})
    runtime_model = _runtime_model_response(record.context.session.metadata.get(RUNTIME_MODEL_METADATA_KEY))
    if runtime_model is None and loop is not None:
        runtime_model = _resolve_model_client_runtime_model(loop, session=record.context.session)
    return HostedAgentSessionResponse(
        sessionId=record.session_id,
        agentName=record.agent_name,
        metadata={
            **dict(record.context.session.metadata),
            # A tool's capabilityCall is only recorded once its handler returns
            # (capability.py:116-120), so `calledAt` cannot tell a client that a
            # tool is running right now. Unanswered tool_use blocks can.
            "turnInFlight": turn_state == inflight.CONTENDED,
            "turnUnfinished": _reportable_death(record.session_id, state=turn_state, messages=messages_snapshot),
            "runningToolCalls": _running_tool_calls(messages_snapshot) if turn_state == inflight.CONTENDED else [],
        },
        runtimeModel=runtime_model,
        policy=HostedSessionPolicyResponse(**session_policy) if session_policy else None,
        focusItems=list(session_snapshot.focus_items),
        artifacts=[_artifact_response(artifact) for artifact in session_snapshot.artifacts],
        capabilityCalls=[_capability_call_response(call) for call in session_snapshot.capability_calls],
        tasks=[_task_response(task) for task in record.context.task_registry.list_for_session(record.session_id)],
        approvals=[_approval_response(approval) for approval in record.approval_requests],
        auditTrail=[_audit_response(event) for event in record.audit_log],
        tools=[_tool_response(tool) for tool in tools],
        messages=[]
        if conversation is None
        else [_message_response(message) for message in messages_snapshot if not is_internal_only_message(message)],
    )


def _tool_invocation_response(result: TerraFinToolInvocationResult) -> HostedToolInvocationResponse:
    task = None
    if result.task is not None:
        task = HostedTaskSummaryResponse(
            taskId=result.task.task_id,
            status=result.task.status,
            description=result.task.description,
        )
    return HostedToolInvocationResponse(
        toolName=result.tool_name,
        capabilityName=result.capability_name,
        executionMode=result.execution_mode,
        payload=dict(result.payload),
        task=task,
    )


def _run_response(
    run_result: TerraFinHostedRunResult,
    *,
    record: TerraFinHostedSessionRecord,
    loop: object | None = None,
    tools: tuple[TerraFinToolDefinition, ...],
) -> HostedAgentRunResponse:
    return HostedAgentRunResponse(
        sessionId=run_result.session_id,
        agentName=run_result.agent_name,
        steps=run_result.steps,
        finalMessage=None if run_result.final_message is None else _message_response(run_result.final_message),
        messagesAdded=[
            _message_response(message)
            for message in run_result.messages_added
            if not is_internal_only_message(message)
        ],
        toolResults=[_tool_invocation_response(result) for result in run_result.tool_results],
        session=_session_response(record, loop=loop, tools=tools),
    )


def _raise_http_error(exc: Exception) -> None:
    # Imported at call time: loading the deepresearch package while `TerraFin.agent` initialises closes an import cycle.
    from TerraFin.agent.deepresearch.flag import DeepResearchDisabledError

    if isinstance(exc, AppRuntimeError):
        raise exc
    if isinstance(exc, HTTPException):
        raise exc
    if isinstance(exc, AgentMemoryDisabledError):
        raise AppRuntimeError(
            str(exc),
            code="agent_memory_disabled",
            status_code=503,
            details={"feature": "agent_memory"},
        ) from exc
    if isinstance(exc, DeepResearchDisabledError):
        raise AppRuntimeError(
            str(exc),
            code="agent_deepresearch_disabled",
            status_code=503,
            details={"feature": "agent_deepresearch"},
        ) from exc
    if isinstance(exc, TerraFinOpenAIConfigError):
        raise AppRuntimeError(
            str(exc),
            code="hosted_agent_not_configured",
            status_code=503,
            details={"feature": "hosted_agent_runtime"},
        ) from exc
    if isinstance(exc, TerraFinModelConfigError):
        raise AppRuntimeError(
            str(exc),
            code="hosted_agent_not_configured",
            status_code=503,
            details={"feature": "hosted_agent_runtime"},
        ) from exc
    if isinstance(exc, TerraFinOpenAIResponseError):
        raise AppRuntimeError(
            str(exc),
            code="hosted_agent_provider_error",
            status_code=502,
            details={"feature": "hosted_agent_runtime"},
        ) from exc
    if isinstance(exc, TerraFinModelResponseError):
        raise AppRuntimeError(
            str(exc),
            code="hosted_agent_provider_error",
            status_code=502,
            details={"feature": "hosted_agent_runtime"},
        ) from exc
    if isinstance(exc, TerraFinAgentPolicyError):
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if isinstance(exc, TerraFinAgentSessionConflictError):
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if isinstance(exc, TerraFinAgentApprovalRequiredError):
        raise HTTPException(
            status_code=409,
            detail={
                "message": str(exc),
                "approvalId": exc.approval.approval_id,
                "status": exc.approval.status,
            },
        ) from exc
    if isinstance(exc, SecEdgarConfigurationError):
        raise AppRuntimeError(
            str(exc),
            code="sec_edgar_not_configured",
            status_code=503,
            details={"feature": "agent_portfolio"},
        ) from exc
    if isinstance(exc, SecEdgarUnavailableError):
        raise AppRuntimeError(
            str(exc),
            code="sec_edgar_unavailable",
            status_code=503,
            details={"feature": "agent_portfolio"},
        ) from exc
    if isinstance(exc, DartConfigurationError):
        raise AppRuntimeError(
            str(exc),
            code="dart_not_configured",
            status_code=503,
            details={"feature": "dart_filings"},
        ) from exc
    if isinstance(exc, DartError):
        raise AppRuntimeError(
            str(exc),
            code="dart_unavailable",
            status_code=503,
            details={"feature": "dart_filings"},
        ) from exc
    if isinstance(exc, KeyError):
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if isinstance(exc, LookupError):
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if isinstance(exc, ValueError):
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    raise HTTPException(status_code=502, detail=str(exc)) from exc


def create_agent_data_router() -> APIRouter:
    router = APIRouter()
    service = TerraFinAgentService()

    @router.get(f"{AGENT_API_PREFIX}/runtime/agents", response_model=HostedAgentCatalogResponse)
    def api_hosted_agent_catalog():
        try:
            loop = get_hosted_agent_loop()
            default_runtime_model, runtime_configured, runtime_setup_message = _resolve_model_client_runtime_status(
                loop
            )
            agents = []
            for definition in loop.runtime.list_agents():
                if is_internal_agent_definition(definition):
                    continue
                agents.append(
                    HostedAgentDefinitionResponse(
                        name=definition.name,
                        description=definition.description,
                        allowedCapabilities=list(definition.allowed_capabilities),
                        defaultDepth=definition.default_depth,
                        defaultView=definition.default_view,
                        chartAccess=definition.chart_access,
                        allowBackgroundTasks=definition.allow_background_tasks,
                        runtimeModel=default_runtime_model,
                        runtimeConfigured=runtime_configured,
                        runtimeSetupMessage=runtime_setup_message,
                        metadata=dict(definition.metadata),
                        tools=[
                            _tool_response(tool) for tool in loop.tool_adapter.list_tools_for_agent(definition.name)
                        ],
                    )
                )
            return HostedAgentCatalogResponse(agents=agents)
        except Exception as exc:
            _raise_http_error(exc)

    @router.post(f"{AGENT_API_PREFIX}/runtime/sessions", response_model=HostedAgentSessionResponse)
    def api_hosted_agent_create_session(request: HostedAgentSessionCreateRequest):
        try:
            loop = get_hosted_agent_loop()
            _raise_if_hosted_runtime_unavailable(loop)
            _raise_if_internal_agent_name(loop, request.agentName)
            conversation = loop.create_session(
                request.agentName,
                session_id=request.sessionId,
                metadata=request.metadata,
                system_prompt=request.systemPrompt,
            )
            record = loop.runtime.get_session_record(conversation.session_id)
            return _session_response(
                record,
                loop=loop,
                tools=loop.tool_adapter.list_tools_for_session(conversation.session_id),
            )
        except Exception as exc:
            _raise_http_error(exc)

    @router.get(f"{AGENT_API_PREFIX}/runtime/sessions", response_model=HostedAgentSessionListResponse)
    def api_hosted_agent_list_sessions():
        try:
            loop = get_hosted_agent_loop()
            summaries = loop.runtime.list_session_summaries()
            return HostedAgentSessionListResponse(
                sessions=[_list_summary_response(summary) for summary in summaries],
            )
        except Exception as exc:
            _raise_http_error(exc)

    @router.get(f"{AGENT_API_PREFIX}/runtime/sessions/{{session_id}}", response_model=HostedAgentSessionResponse)
    def api_hosted_agent_get_session(session_id: str):
        try:
            loop = get_hosted_agent_loop()
            record = _get_public_session_record(loop, session_id)
            return _session_response(
                record,
                loop=loop,
                tools=loop.tool_adapter.list_tools_for_session(session_id),
            )
        except Exception as exc:
            _raise_http_error(exc)

    @router.delete(
        f"{AGENT_API_PREFIX}/runtime/sessions/{{session_id}}",
        response_model=HostedAgentSessionDeleteResponse,
    )
    def api_hosted_agent_delete_session(session_id: str):
        try:
            loop = get_hosted_agent_loop()
            _get_public_session_record(loop, session_id)
            removed = loop.runtime.delete_session(session_id)
            forget_conversation = getattr(loop, "forget_conversation", None)
            if callable(forget_conversation):
                forget_conversation(session_id)
            _forget_transcript_stamp(session_id)
            return HostedAgentSessionDeleteResponse(
                sessionId=removed.session_id,
                deletedAt=removed.updated_at.isoformat(),
            )
        except Exception as exc:
            _raise_http_error(exc)

    @router.put(
        f"{AGENT_API_PREFIX}/runtime/view-contexts/{{context_id}}",
        response_model=HostedViewContextResponse,
    )
    def api_hosted_agent_upsert_view_context(
        context_id: str,
        request: HostedViewContextUpdateRequest,
    ):
        try:
            loop = get_hosted_agent_loop()
            record = loop.runtime.upsert_view_context(
                context_id,
                route=request.route,
                page_type=request.pageType,
                title=request.title,
                summary=request.summary,
                selection=request.selection,
                entities=request.entities,
                metadata=request.metadata,
            )
            return _view_context_response(record)
        except Exception as exc:
            _raise_http_error(exc)

    @router.get(
        f"{AGENT_API_PREFIX}/runtime/view-contexts/{{context_id}}",
        response_model=HostedViewContextResponse,
    )
    def api_hosted_agent_get_view_context(context_id: str):
        try:
            loop = get_hosted_agent_loop()
            return _view_context_response(loop.runtime.get_view_context(context_id))
        except Exception as exc:
            _raise_http_error(exc)

    @router.post(
        f"{AGENT_API_PREFIX}/runtime/sessions/{{session_id}}/messages",
        response_model=HostedAgentRunResponse,
    )
    def api_hosted_agent_submit_message(session_id: str, request: HostedAgentMessageRequest):
        try:
            loop = get_hosted_agent_loop()
            record = _get_public_session_record(loop, session_id)
            _raise_if_hosted_runtime_unavailable(loop, session=record.context.session)
            # Refresh the session's viewContextId link before running the loop
            # so `current_view_context` reads the user's live view, not the
            # stale snapshot captured at session-creation time.
            if request.viewContextId:
                loop.runtime.relink_session_view_context(session_id, request.viewContextId)
            if not _claim_turn(session_id):
                # A code, not a bare 409. `_raise_http_error` mints 409 for two
                # other exception classes (session conflict, approval required),
                # so a client keying on the status alone reads "your message was
                # never appended" off a status that does not mean that. Both are
                # unreachable from this route today — one is delete-only, the
                # other is swallowed into a tool payload — which makes the bare
                # status correct by accident of two handlers elsewhere rather
                # than by anything the status guarantees.
                raise AppRuntimeError(
                    "Another window or session is already running a turn on this chat.",
                    code=TURN_IN_FLIGHT_ERROR_CODE,
                    status_code=409,
                    details={"feature": "hosted_agent_runtime"},
                )
            try:
                run_result = loop.submit_user_message(session_id, request.content)
            finally:
                # Stamp first, or a concurrent GET reloads the whole transcript
                # for this process's own append. Nested, because
                # `_mark_turn_finished` is the only release of the claim and the
                # flock: a raise from the stamp would wedge the session.
                try:
                    _note_transcript_stamp(loop, session_id)
                finally:
                    _mark_turn_finished(session_id)
            record = _get_public_session_record(loop, session_id)
            return _run_response(
                run_result,
                record=record,
                loop=loop,
                tools=loop.tool_adapter.list_tools_for_session(session_id),
            )
        except Exception as exc:
            _raise_http_error(exc)

    @router.post(
        f"{AGENT_API_PREFIX}/runtime/sessions/{{session_id}}/interrupt",
        response_model=HostedTurnInterruptResponse,
    )
    def api_hosted_agent_interrupt_turn(session_id: str):
        try:
            loop = get_hosted_agent_loop()
            _get_public_session_record(loop, session_id)
            # Recorded unless the session is demonstrably idle. The running turn
            # reads it from the store between steps and between tool calls, and
            # a later turn ignores it.
            requested = _turn_state(session_id) != inflight.FREE
            if requested:
                loop.runtime.request_turn_interrupt(session_id)
            return HostedTurnInterruptResponse(sessionId=session_id, interruptRequested=requested)
        except Exception as exc:
            _raise_http_error(exc)

    @router.get(
        f"{AGENT_API_PREFIX}/runtime/sessions/{{session_id}}/tasks",
        response_model=HostedTaskListResponse,
    )
    def api_hosted_agent_list_tasks(session_id: str):
        try:
            loop = get_hosted_agent_loop()
            tasks = loop.runtime.list_public_session_tasks(session_id)
            return HostedTaskListResponse(
                sessionId=session_id,
                tasks=[_task_response(task) for task in tasks],
            )
        except Exception as exc:
            _raise_http_error(exc)

    @router.get(
        f"{AGENT_API_PREFIX}/runtime/sessions/{{session_id}}/approvals",
        response_model=HostedApprovalListResponse,
    )
    def api_hosted_agent_list_approvals(session_id: str):
        try:
            loop = get_hosted_agent_loop()
            approvals = loop.runtime.list_public_session_approvals(session_id)
            return HostedApprovalListResponse(
                sessionId=session_id,
                approvals=[_approval_response(approval) for approval in approvals],
            )
        except Exception as exc:
            _raise_http_error(exc)

    @router.get(f"{AGENT_API_PREFIX}/runtime/tasks/{{task_id}}", response_model=HostedTaskResponse)
    def api_hosted_agent_get_task(task_id: str):
        try:
            loop = get_hosted_agent_loop()
            return _task_response(loop.runtime.get_public_task(task_id))
        except Exception as exc:
            _raise_http_error(exc)

    @router.get(f"{AGENT_API_PREFIX}/runtime/approvals/{{approval_id}}", response_model=HostedApprovalResponse)
    def api_hosted_agent_get_approval(approval_id: str):
        try:
            loop = get_hosted_agent_loop()
            return _approval_response(loop.runtime.get_public_approval(approval_id))
        except Exception as exc:
            _raise_http_error(exc)

    @router.post(f"{AGENT_API_PREFIX}/runtime/tasks/{{task_id}}/cancel", response_model=HostedTaskResponse)
    def api_hosted_agent_cancel_task(task_id: str):
        try:
            loop = get_hosted_agent_loop()
            return _task_response(loop.runtime.cancel_public_task(task_id))
        except Exception as exc:
            _raise_http_error(exc)

    @router.post(
        f"{AGENT_API_PREFIX}/runtime/approvals/{{approval_id}}/approve",
        response_model=HostedApprovalResponse,
    )
    def api_hosted_agent_approve_approval(
        approval_id: str,
        request: HostedApprovalDecisionRequest,
    ):
        try:
            loop = get_hosted_agent_loop()
            return _approval_response(loop.runtime.approve_public_approval(approval_id, note=request.note))
        except Exception as exc:
            _raise_http_error(exc)

    @router.post(
        f"{AGENT_API_PREFIX}/runtime/approvals/{{approval_id}}/deny",
        response_model=HostedApprovalResponse,
    )
    def api_hosted_agent_deny_approval(
        approval_id: str,
        request: HostedApprovalDecisionRequest,
    ):
        try:
            loop = get_hosted_agent_loop()
            return _approval_response(loop.runtime.deny_public_approval(approval_id, note=request.note))
        except Exception as exc:
            _raise_http_error(exc)

    @router.get(f"{AGENT_API_PREFIX}/resolve", response_model=ResolveResponse)
    def api_agent_resolve(q: str = Query(..., min_length=1)):
        try:
            return ResolveResponse(**service.resolve(q))
        except Exception as exc:
            _raise_http_error(exc)

    @router.get(f"{AGENT_API_PREFIX}/indicator-search", response_model=IndicatorSearchResponse)
    def api_agent_indicator_search(
        q: str = Query(..., min_length=1),
        limit: int = Query(default=10, ge=1, le=50),
    ):
        try:
            return IndicatorSearchResponse(**service.indicator_search(q, limit=limit))
        except Exception as exc:
            _raise_http_error(exc)

    @router.get(f"{AGENT_API_PREFIX}/market-data", response_model=MarketDataResponse)
    def api_agent_market_data(
        ticker: str = Query(..., min_length=1),
        depth: str = Query(default="auto", pattern="^(auto|recent|full)$"),
        view: str = Query(default="daily", pattern="^(daily|weekly|monthly|yearly)$"),
    ):
        try:
            return MarketDataResponse(**service.market_data(ticker, depth=depth, view=view))
        except Exception as exc:
            _raise_http_error(exc)

    @router.get(f"{AGENT_API_PREFIX}/indicators", response_model=IndicatorsResponse)
    def api_agent_indicators(
        ticker: str = Query(..., min_length=1),
        indicators: str = Query(..., min_length=1),
        depth: str = Query(default="auto", pattern="^(auto|recent|full)$"),
        view: str = Query(default="daily", pattern="^(daily|weekly|monthly|yearly)$"),
    ):
        try:
            return IndicatorsResponse(**service.indicators(ticker, indicators, depth=depth, view=view))
        except Exception as exc:
            _raise_http_error(exc)

    @router.get(f"{AGENT_API_PREFIX}/patterns", response_model=PatternsResponse)
    def api_agent_patterns(
        ticker: str = Query(..., min_length=1),
        depth: str = Query(default="auto", pattern="^(auto|recent|full)$"),
        view: str = Query(default="daily", pattern="^(daily|weekly|monthly|yearly)$"),
    ):
        try:
            return PatternsResponse(**service.patterns(ticker, depth=depth, view=view))
        except Exception as exc:
            _raise_http_error(exc)

    @router.get(f"{AGENT_API_PREFIX}/news", response_model=NewsResponse)
    def api_agent_news(
        ticker: str | None = Query(default=None),
        query: str | None = Query(default=None, description="Free-form query; use instead of ticker"),
        days: int = Query(default=7, ge=1, le=90),
        limit: int = Query(default=25, ge=1, le=100),
    ):
        try:
            return NewsResponse(**service.news(ticker, query=query, days=days, limit=limit))
        except Exception as exc:
            _raise_http_error(exc)

    @router.get(f"{AGENT_API_PREFIX}/consensus", response_model=ConsensusResponse)
    def api_agent_consensus(ticker: str = Query(..., min_length=1)):
        try:
            return ConsensusResponse(**service.consensus(ticker))
        except Exception as exc:
            _raise_http_error(exc)

    @router.get(f"{AGENT_API_PREFIX}/pattern-scan", response_model=PatternScanResponse)
    def api_agent_pattern_scan(
        group: str | None = Query(default=None),
        tickers: str | None = Query(
            default=None,
            max_length=4000,
            description="Comma-separated symbols (max ~500); omit to scan the watchlist",
        ),
        severity_min: str = Query(default="low", pattern="^(low|medium|high)$"),
        limit: int = Query(default=200, ge=1, le=1000),
    ):
        try:
            return PatternScanResponse(
                **service.pattern_scan(group=group, tickers=tickers, severity_min=severity_min, limit=limit)
            )
        except Exception as exc:
            _raise_http_error(exc)

    @router.get(f"{AGENT_API_PREFIX}/market-snapshot", response_model=MarketSnapshotResponse)
    def api_agent_market_snapshot(
        ticker: str = Query(..., min_length=1),
        depth: str = Query(default="auto", pattern="^(auto|recent|full)$"),
        view: str = Query(default="daily", pattern="^(daily|weekly|monthly|yearly)$"),
        force_refresh: bool = Query(default=False),
    ):
        try:
            return MarketSnapshotResponse(
                **service.market_snapshot(ticker, depth=depth, view=view, force_refresh=force_refresh)
            )
        except Exception as exc:
            _raise_http_error(exc)

    @router.get(f"{AGENT_API_PREFIX}/company", response_model=CompanyInfoResponse)
    def api_agent_company(ticker: str = Query(..., min_length=1)):
        try:
            return CompanyInfoResponse(**service.company_info(ticker))
        except Exception as exc:
            _raise_http_error(exc)

    @router.get(f"{AGENT_API_PREFIX}/etf-profile", response_model=EtfProfileResponse)
    def api_agent_etf_profile(ticker: str = Query(..., min_length=1)):
        try:
            return EtfProfileResponse(**service.etf_profile(ticker))
        except Exception as exc:
            _raise_http_error(exc)

    @router.get(f"{AGENT_API_PREFIX}/earnings", response_model=EarningsResponse)
    def api_agent_earnings(ticker: str = Query(..., min_length=1)):
        try:
            return EarningsResponse(**service.earnings(ticker))
        except Exception as exc:
            _raise_http_error(exc)

    @router.get(f"{AGENT_API_PREFIX}/financials", response_model=FinancialStatementResponse)
    def api_agent_financials(
        ticker: str = Query(..., min_length=1),
        statement: str = Query(default="income", pattern="^(income|balance|cashflow)$"),
        period: str = Query(default="annual", pattern="^(annual|quarter)$"),
    ):
        try:
            return FinancialStatementResponse(**service.financials(ticker, statement=statement, period=period))
        except Exception as exc:
            _raise_http_error(exc)

    @router.get(f"{AGENT_API_PREFIX}/portfolio", response_model=PortfolioResponse)
    def api_agent_portfolio(guru: str = Query(..., min_length=1)):
        try:
            return PortfolioResponse(**service.portfolio(guru))
        except Exception as exc:
            _raise_http_error(exc)

    @router.get(f"{AGENT_API_PREFIX}/economic", response_model=EconomicResponse)
    def api_agent_economic(indicators: str = Query(..., min_length=1)):
        try:
            return EconomicResponse(**service.economic(indicators))
        except Exception as exc:
            _raise_http_error(exc)

    @router.get(f"{AGENT_API_PREFIX}/macro-focus", response_model=MacroFocusResponse)
    def api_agent_macro_focus(
        name: str = Query(..., min_length=1),
        depth: str = Query(default="auto", pattern="^(auto|recent|full)$"),
        view: str = Query(default="daily", pattern="^(daily|weekly|monthly|yearly)$"),
    ):
        try:
            return MacroFocusResponse(**service.macro_focus(name, depth=depth, view=view))
        except Exception as exc:
            _raise_http_error(exc)

    @router.get(f"{AGENT_API_PREFIX}/lppl", response_model=LPPLAnalysisResponse)
    def api_agent_lppl(
        name: str = Query(..., min_length=1),
        depth: str = Query(default="auto", pattern="^(auto|recent|full)$"),
        view: str = Query(default="daily", pattern="^(daily|weekly|monthly|yearly)$"),
    ):
        try:
            return LPPLAnalysisResponse(**service.lppl_analysis(name, depth=depth, view=view))
        except Exception as exc:
            _raise_http_error(exc)

    @router.get(f"{AGENT_API_PREFIX}/calendar", response_model=CalendarResponse)
    def api_agent_calendar(
        month: int = Query(..., ge=1, le=12),
        year: int = Query(..., ge=1970, le=2200),
        categories: str | None = Query(default=None),
        limit: int | None = Query(default=None, ge=1, le=500),
    ):
        try:
            return CalendarResponse(
                **service.calendar_events(year=year, month=month, categories=categories, limit=limit)
            )
        except Exception as exc:
            _raise_http_error(exc)

    # ------------------------------------------------------------------
    # Stateless capability routes for the rest of the agent surface.
    # These mirror the hosted-runtime tool registry one-to-one so external
    # HTTP-only agents (Claude Code consuming SKILL.md, n8n flows, etc.) have
    # parity with internally-hosted agents. Response payloads are returned as
    # raw dicts pending the dedicated Pydantic response models tracked
    # separately. Each route is a thin pass-through to TerraFinAgentService.
    # ------------------------------------------------------------------

    @router.get(f"{AGENT_API_PREFIX}/valuation")
    def api_agent_valuation(
        ticker: str = Query(..., min_length=1),
        projection_years: int | None = Query(default=None, ge=1, le=20),
        fcf_base_source: str | None = Query(default=None, pattern="^(auto|3yr_avg|ttm|latest_annual)$"),
        breakeven_year: int | None = Query(default=None, ge=1, le=15),
        breakeven_cash_flow_per_share: float | None = Query(default=None),
        post_breakeven_growth_pct: float | None = Query(default=None),
    ) -> dict:
        try:
            return service.valuation(
                ticker,
                projection_years=projection_years,
                fcf_base_source=fcf_base_source,
                breakeven_year=breakeven_year,
                breakeven_cash_flow_per_share=breakeven_cash_flow_per_share,
                post_breakeven_growth_pct=post_breakeven_growth_pct,
            )
        except Exception as exc:
            _raise_http_error(exc)

    @router.get(f"{AGENT_API_PREFIX}/fcf-history")
    def api_agent_fcf_history(
        ticker: str = Query(..., min_length=1),
        years: int = Query(default=10, ge=1, le=20),
    ) -> dict:
        from TerraFin.interface.pages.stock.payloads import build_fcf_history_payload

        try:
            return build_fcf_history_payload(ticker, years=years)
        except Exception as exc:
            _raise_http_error(exc)

    @router.get(f"{AGENT_API_PREFIX}/similarity-search")
    def api_agent_similarity_search(
        ticker: str = Query(..., min_length=1),
        universe: str = Query(
            default="sp500+nasdaq100+kospi200",
            pattern="^(sp500|nasdaq100|kospi200|sp500\\+kospi200|sp500\\+nasdaq100\\+kospi200|watchlist)$",
        ),
        period: str = Query(default="1y", pattern="^(1y|2y|6m)$"),
        top_n: int = Query(default=20, ge=1, le=50),
    ) -> dict:
        try:
            return service.similarity_search(ticker=ticker, universe=universe, period=period, top_n=top_n)
        except Exception as exc:
            _raise_http_error(exc)

    @router.get(f"{AGENT_API_PREFIX}/sp500-dcf")
    def api_agent_sp500_dcf() -> dict:
        try:
            return service.sp500_dcf()
        except Exception as exc:
            _raise_http_error(exc)

    @router.get(f"{AGENT_API_PREFIX}/fundamental-screen")
    def api_agent_fundamental_screen(ticker: str = Query(..., min_length=1)) -> dict:
        try:
            return service.fundamental_screen(ticker)
        except Exception as exc:
            _raise_http_error(exc)

    @router.get(f"{AGENT_API_PREFIX}/growth-series")
    def api_agent_growth_series(ticker: str = Query(..., min_length=1)) -> dict:
        try:
            return service.growth_series(ticker)
        except Exception as exc:
            _raise_http_error(exc)

    @router.get(f"{AGENT_API_PREFIX}/risk-profile")
    def api_agent_risk_profile(
        name: str = Query(..., min_length=1),
        depth: str = Query(default="auto", pattern="^(auto|recent|full)$"),
    ) -> dict:
        try:
            return service.risk_profile(name, depth=depth)
        except Exception as exc:
            _raise_http_error(exc)

    @router.get(f"{AGENT_API_PREFIX}/beta-estimate")
    def api_agent_beta_estimate(ticker: str = Query(..., min_length=1)) -> dict:
        try:
            return service.beta_estimate(ticker)
        except Exception as exc:
            _raise_http_error(exc)

    @router.get(f"{AGENT_API_PREFIX}/sec-filings")
    def api_agent_sec_filings(ticker: str = Query(..., min_length=1)) -> dict:
        try:
            return service.sec_filings(ticker)
        except Exception as exc:
            _raise_http_error(exc)

    @router.get(f"{AGENT_API_PREFIX}/sec-filing-document")
    def api_agent_sec_filing_document(
        ticker: str = Query(..., min_length=1),
        accession: str = Query(..., min_length=1),
        primaryDocument: str = Query(..., min_length=1),
        form: str = Query(default="10-Q", min_length=1),
    ) -> dict:
        try:
            return service.sec_filing_document(ticker, accession, primaryDocument, form=form)
        except Exception as exc:
            _raise_http_error(exc)

    @router.get(f"{AGENT_API_PREFIX}/sec-filing-section")
    def api_agent_sec_filing_section(
        ticker: str = Query(..., min_length=1),
        accession: str = Query(..., min_length=1),
        primaryDocument: str = Query(..., min_length=1),
        sectionSlug: str = Query(..., min_length=1),
        form: str = Query(default="10-Q", min_length=1),
    ) -> dict:
        try:
            return service.sec_filing_section(ticker, accession, primaryDocument, sectionSlug, form=form)
        except Exception as exc:
            _raise_http_error(exc)

    @router.get(f"{AGENT_API_PREFIX}/dart-filings")
    def api_agent_dart_filings(
        ticker: str = Query(..., min_length=1),
        start_date: str | None = Query(default=None),
        end_date: str | None = Query(default=None),
        kind: str = Query(default="A"),
    ) -> dict:
        try:
            return service.dart_filings(ticker, start_date=start_date, end_date=end_date, kind=kind)
        except Exception as exc:
            _raise_http_error(exc)

    @router.get(f"{AGENT_API_PREFIX}/dart-filing-document")
    def api_agent_dart_filing_document(
        rcept_no: str = Query(..., min_length=1),
        ticker: str | None = Query(default=None),
    ) -> dict:
        try:
            return service.dart_filing_document(rcept_no, ticker=ticker)
        except Exception as exc:
            _raise_http_error(exc)

    @router.get(f"{AGENT_API_PREFIX}/dart-filing-section")
    def api_agent_dart_filing_section(
        rcept_no: str = Query(..., min_length=1),
        section: str = Query(..., min_length=1),
        ticker: str | None = Query(default=None),
    ) -> dict:
        try:
            return service.dart_filing_section(rcept_no, section, ticker=ticker)
        except Exception as exc:
            _raise_http_error(exc)

    @router.get(f"{AGENT_API_PREFIX}/dart-financial-statements")
    def api_agent_dart_financial_statements(
        ticker: str = Query(..., min_length=1),
        year: int = Query(..., ge=2015),
        report: str = Query(default="annual"),
        fs_div: str = Query(default="CFS"),
        statement: str | None = Query(default=None),
    ) -> dict:
        try:
            return service.dart_financial_statements(ticker, year, report=report, fs_div=fs_div, statement=statement)
        except Exception as exc:
            _raise_http_error(exc)

    @router.get(f"{AGENT_API_PREFIX}/filed-statements")
    def api_agent_filed_statements(
        ticker: str = Query(..., min_length=1),
        period_end: str = Query(..., min_length=1),
    ) -> dict:
        try:
            return service.filed_statements(ticker, period_end)
        except Exception as exc:
            _raise_http_error(exc)

    @router.get(f"{AGENT_API_PREFIX}/fear-greed")
    def api_agent_fear_greed() -> dict:
        try:
            return service.fear_greed()
        except Exception as exc:
            _raise_http_error(exc)

    @router.get(f"{AGENT_API_PREFIX}/top-companies")
    def api_agent_top_companies() -> dict:
        try:
            return service.top_companies()
        except Exception as exc:
            _raise_http_error(exc)

    @router.get(f"{AGENT_API_PREFIX}/market-regime")
    def api_agent_market_regime() -> dict:
        try:
            return service.market_regime()
        except Exception as exc:
            _raise_http_error(exc)

    @router.get(f"{AGENT_API_PREFIX}/trailing-forward-pe")
    def api_agent_trailing_forward_pe() -> dict:
        try:
            return service.trailing_forward_pe()
        except Exception as exc:
            _raise_http_error(exc)

    @router.get(f"{AGENT_API_PREFIX}/sector-strength")
    def api_agent_sector_strength() -> dict:
        try:
            return service.sector_strength()
        except Exception as exc:
            _raise_http_error(exc)

    @router.get(f"{AGENT_API_PREFIX}/market-breadth")
    def api_agent_market_breadth() -> dict:
        try:
            return service.market_breadth()
        except Exception as exc:
            _raise_http_error(exc)

    @router.get(f"{AGENT_API_PREFIX}/watchlist")
    def api_agent_watchlist() -> dict:
        try:
            return service.watchlist()
        except Exception as exc:
            _raise_http_error(exc)

    @router.get(f"{AGENT_API_PREFIX}/market-state")
    def api_agent_market_state(horizon: str | None = Query(default=None)) -> dict:
        try:
            return service.market_state(horizon=horizon)
        except Exception as exc:
            _raise_http_error(exc)

    @router.get(f"{AGENT_API_PREFIX}/working-memory")
    def api_agent_working_memory(focus: str | None = Query(default=None)) -> dict:
        try:
            return service.working_memory(focus=focus)
        except Exception as exc:
            _raise_http_error(exc)

    @router.get(f"{AGENT_API_PREFIX}/holdings-snapshot")
    def api_agent_holdings_snapshot() -> dict:
        try:
            return service.holdings_snapshot()
        except Exception as exc:
            _raise_http_error(exc)

    @router.get(f"{AGENT_API_PREFIX}/interests-snapshot")
    def api_agent_interests_snapshot() -> dict:
        try:
            return service.interests_snapshot()
        except Exception as exc:
            _raise_http_error(exc)

    @router.get(f"{AGENT_API_PREFIX}/research-notes")
    def api_agent_research_notes(limit: int = Query(default=20, ge=1, le=100)) -> dict:
        try:
            return service.research_notes(limit=limit)
        except Exception as exc:
            _raise_http_error(exc)

    @router.get(f"{AGENT_API_PREFIX}/memory-get")
    def api_agent_memory_get(symbol: str = Query(..., min_length=1)) -> dict:
        try:
            return service.memory_get(symbol)
        except Exception as exc:
            _raise_http_error(exc)

    # Memory writers take only application/json: a cross-site JSON post needs a CORS preflight, never granted here.
    @router.post(f"{AGENT_API_PREFIX}/remember-holding")
    def api_agent_remember_holding(
        symbol: str = Body(..., min_length=1, embed=True),
        cost_basis: str | float | int | None = Body(default=None, embed=True),
        size_hint: str | None = Body(default=None, embed=True),
        clear_cost: bool = Body(default=False, embed=True),
        add_on: bool = Body(default=False, embed=True),
        content_type: str = Header(default=""),
    ) -> dict:
        try:
            if content_type.split(";")[0].strip().lower() != "application/json":
                raise ValueError("memory writes take an application/json body")
            return service.remember_holding(
                symbol, cost_basis=cost_basis, size_hint=size_hint, clear_cost=clear_cost, add_on=add_on
            )
        except Exception as exc:
            _raise_http_error(exc)

    @router.post(f"{AGENT_API_PREFIX}/close-holding")
    def api_agent_close_holding(
        symbol: str = Body(..., min_length=1, embed=True),
        forget: bool = Body(default=False, embed=True),
        content_type: str = Header(default=""),
    ) -> dict:
        try:
            if content_type.split(";")[0].strip().lower() != "application/json":
                raise ValueError("memory writes take an application/json body")
            return service.close_holding(symbol, forget=forget)
        except Exception as exc:
            _raise_http_error(exc)

    # The Memory drawer's reset: no capability and out of the schema, so no tool, skill or schema reader finds it.
    @router.post(f"{AGENT_API_PREFIX}/reset-memory", include_in_schema=False)
    def api_agent_reset_memory(
        confirm: bool = Body(..., embed=True),
        content_type: str = Header(default=""),
    ) -> dict:
        try:
            if content_type.split(";")[0].strip().lower() != "application/json":
                raise ValueError("reset-memory takes an application/json body")
            if not confirm:
                raise ValueError("confirm must be true")
            if not agent_memory_enabled():
                raise AgentMemoryDisabledError()
            # A running turn or task could write memory right after the reset, so the reset is refused while they run.
            with _IN_FLIGHT_LOCK:
                turn_running = bool(_IN_FLIGHT_HANDLES)
            if turn_running or hosted_tasks_running():
                raise AppRuntimeError(
                    "A reply or a background task, including one still being cancelled, is running. Reset memory after it finishes.",
                    code="agent_memory_reset_busy",
                    status_code=409,
                )
            return service.reset_memory()
        except Exception as exc:
            _raise_http_error(exc)

    @router.post(f"{AGENT_API_PREFIX}/remember-interest")
    def api_agent_remember_interest(
        symbol: str = Body(..., min_length=1, embed=True),
        why: str | None = Body(default=None, embed=True),
        content_type: str = Header(default=""),
    ) -> dict:
        try:
            if content_type.split(";")[0].strip().lower() != "application/json":
                raise ValueError("memory writes take an application/json body")
            return service.remember_interest(symbol, why=why)
        except Exception as exc:
            _raise_http_error(exc)

    @router.post(f"{AGENT_API_PREFIX}/forget-interest")
    def api_agent_forget_interest(
        symbol: str = Body(..., min_length=1, embed=True),
        content_type: str = Header(default=""),
    ) -> dict:
        try:
            if content_type.split(";")[0].strip().lower() != "application/json":
                raise ValueError("memory writes take an application/json body")
            return service.forget_interest(symbol)
        except Exception as exc:
            _raise_http_error(exc)

    @router.post(f"{AGENT_API_PREFIX}/retire-market-claim")
    def api_agent_retire_market_claim(
        horizon: str = Body(..., min_length=1, embed=True),
        key: str = Body(..., min_length=1, embed=True),
        content_type: str = Header(default=""),
    ) -> dict:
        try:
            if content_type.split(";")[0].strip().lower() != "application/json":
                raise ValueError("memory writes take an application/json body")
            return service.retire_market_claim(horizon, key)
        except Exception as exc:
            _raise_http_error(exc)

    @router.post(f"{AGENT_API_PREFIX}/put-market-state")
    def api_agent_put_market_state(
        horizon: str = Body(..., min_length=1, embed=True),
        key: str = Body(..., min_length=1, embed=True),
        claim: str = Body(..., min_length=1, embed=True),
        as_of: str | None = Body(default=None, embed=True),
        source: str = Body(default="manual", embed=True),
        content_type: str = Header(default=""),
    ) -> dict:
        try:
            if content_type.split(";")[0].strip().lower() != "application/json":
                raise ValueError("memory writes take an application/json body")
            return service.put_market_state(horizon, key, claim, as_of=as_of, source=source)
        except Exception as exc:
            _raise_http_error(exc)

    return router
