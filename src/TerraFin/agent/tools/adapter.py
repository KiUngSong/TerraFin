"""TerraFinHostedToolAdapter — surfaces capabilities as tool definitions and
runs tool calls against the hosted runtime."""

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from ..contracts.definitions import TerraFinAgentDefinition, is_internal_agent_definition
from ..contracts.tool_contracts import (
    ASK_USER_TOOL_NAME,
    HOSTED_TOOL_CONTRACT_VERSION,
    get_hosted_tool_contract,
    validate_tool_arguments,
)
from ..memory.flag import MEMORY_TOOL_NAMES, agent_memory_enabled
from ..runtime.capability import TerraFinCapability
from ..runtime.context_budget import READ_TOOL_RESULT_TOOL_NAME
from ..runtime.errors import TerraFinAgentApprovalRequiredError
from ..runtime.hosted import TerraFinHostedAgentRuntime
from ..runtime.tasks import TerraFinTaskRecord
from .normalize import (
    _PERSONA_CONSULT_TOOLS,
    _looks_like_descriptive_phrase,
    _looks_like_equity_index_or_etf,
    _normalize_common_alias_arguments,
    _optional_string,
    _repair_macro_focus_name,
    _repair_symbol_or_name,
)
from .types import (
    TerraFinToolDefinition,
    TerraFinToolInvocationResult,
    ToolExecutionMode,
    _ToolErrorDisposition,
)


if TYPE_CHECKING:
    from ..runtime.loop import TerraFinHostedAgentLoop


def _deepresearch_enabled() -> bool:
    try:
        from TerraFin.agent.deepresearch import deepresearch_enabled

        return deepresearch_enabled()
    except Exception:
        return False


def _deepresearch_tool_names() -> frozenset[str]:
    try:
        from TerraFin.agent.deepresearch import DEEPRESEARCH_TOOL_NAMES

        return DEEPRESEARCH_TOOL_NAMES
    except Exception:
        return frozenset()


def _ask_user_payload(arguments: Mapping[str, Any]) -> dict[str, Any]:
    """The question and its options as the chat shows them: trimmed, blanks and repeats dropped."""
    options: list[str] = []
    for option in arguments.get("options") or []:
        label = _optional_string(option)
        if label and label not in options:
            options.append(label)
    return {
        "accepted": True,
        "question": _optional_string(arguments.get("question")) or "",
        "options": options,
        "note": "Shown to the user. Your turn ends here; the answer arrives as the user's next message.",
    }


class TerraFinHostedToolAdapter:
    def __init__(self, runtime: TerraFinHostedAgentRuntime) -> None:
        self.runtime = runtime
        # The loop reference is injected after loop construction because the
        # adapter and loop are mutually dependent: the loop owns the adapter;
        # the adapter needs the loop to dispatch `consult_<persona>` tools
        # (persona subagents are full model loops, which the top-level loop
        # runs). Plain session-scoped capability calls don't need the loop —
        # they go through `runtime.invoke`.
        self._loop: "TerraFinHostedAgentLoop | None" = None

    def attach_loop(self, loop: "TerraFinHostedAgentLoop") -> None:
        self._loop = loop

    def list_tools_for_agent(self, agent_name: str) -> tuple[TerraFinToolDefinition, ...]:
        definition = self.runtime.get_agent_definition(agent_name)
        return self._tools_for_definition(definition)

    def list_tools_for_session(self, session_id: str) -> tuple[TerraFinToolDefinition, ...]:
        definition = self.runtime.get_session_definition(session_id)
        return self._tools_for_definition(definition)

    def list_function_tools_for_agent(self, agent_name: str) -> list[dict[str, Any]]:
        return [tool.as_function_tool() for tool in self.list_tools_for_agent(agent_name)]

    def list_function_tools_for_session(self, session_id: str) -> list[dict[str, Any]]:
        return [tool.as_function_tool() for tool in self.list_tools_for_session(session_id)]

    def get_tool_for_agent(self, agent_name: str, tool_name: str) -> TerraFinToolDefinition:
        tools = {tool.name: tool for tool in self.list_tools_for_agent(agent_name)}
        try:
            return tools[tool_name]
        except KeyError as exc:
            raise KeyError(f"Unknown TerraFin hosted tool '{tool_name}' for agent '{agent_name}'.") from exc

    def run_tool(
        self,
        session_id: str,
        tool_name: str,
        arguments: Mapping[str, Any] | None = None,
        *,
        call_id: str | None = None,
    ) -> TerraFinToolInvocationResult:
        tool = self._get_tool_for_session(session_id, tool_name)
        payload: dict[str, Any]
        task: TerraFinTaskRecord | None = None
        resolved_arguments = _normalize_common_alias_arguments(dict(arguments or {}))
        # Validate AFTER alias normalisation (so documented aliases are accepted)
        # and BEFORE dispatch (so nothing undeclared reaches a handler).
        schema_result, resolved_arguments = self._preflight_argument_schema(tool, session_id, resolved_arguments)
        if schema_result is not None:
            return schema_result
        preflight_result = self._preflight_tool_misuse(tool, session_id, resolved_arguments)
        if preflight_result is not None:
            return preflight_result
        try:
            if tool.name == "current_view_context":
                payload = self.runtime.read_linked_view_context(
                    session_id,
                    view_context_id=_optional_string(resolved_arguments.get("viewContextId")),
                )
            elif tool.name == READ_TOOL_RESULT_TOOL_NAME:
                payload = self.runtime.read_tool_result(
                    session_id,
                    call_id=_optional_string(resolved_arguments.get("call_id")),
                    task_id=_optional_string(resolved_arguments.get("task_id")),
                    offset=resolved_arguments.get("offset") or 0,
                    limit=resolved_arguments.get("limit") or 8000,
                )
            elif tool.name == ASK_USER_TOOL_NAME:
                payload = _ask_user_payload(resolved_arguments)
            elif tool.name in _PERSONA_CONSULT_TOOLS:
                if self._loop is None:
                    raise RuntimeError(
                        "Tool adapter has no loop reference; consult_<persona> "
                        "tools require `attach_loop(...)` to have been called "
                        "after loop construction."
                    )
                guru_name = _PERSONA_CONSULT_TOOLS[tool.name]
                question = _optional_string(resolved_arguments.get("question")) or ""
                if not question:
                    raise ValueError(f"{tool.name} requires a non-empty `question` argument.")
                payload = self._loop.consult_guru(session_id, guru_name, question)
            elif tool.execution_mode == "task":
                task = self.runtime.start_task(
                    session_id,
                    tool.capability_name,
                    origin_tool_call_id=call_id,
                    **resolved_arguments,
                )
                payload = {
                    "accepted": True,
                    "taskId": task.task_id,
                    "status": task.status,
                }
            else:
                payload = self.runtime.invoke(session_id, tool.capability_name, **resolved_arguments)
        except TerraFinAgentApprovalRequiredError as exc:
            payload = {
                "accepted": False,
                "approvalRequired": True,
                "approval": {
                    "approvalId": exc.approval.approval_id,
                    "status": exc.approval.status,
                    "action": exc.approval.action,
                    "capabilityName": exc.approval.capability_name,
                    "toolName": exc.approval.tool_name,
                    "reason": exc.approval.reason,
                },
            }
        except Exception as exc:
            retry_error: Exception | None = None
            retried_arguments = self._repair_retryable_arguments(tool, resolved_arguments, exc)
            if retried_arguments is not None:
                # A repaired retry runs under the same guard as the first
                # attempt: an exception escaping `run_tool` leaves the model's
                # tool call with no result and kills the whole turn. A retry
                # that fails again is classified from the original error.
                try:
                    if tool.name == "current_view_context":
                        payload = self.runtime.read_linked_view_context(
                            session_id,
                            view_context_id=_optional_string(retried_arguments.get("viewContextId")),
                        )
                    elif tool.execution_mode == "task":
                        task = self.runtime.start_task(
                            session_id,
                            tool.capability_name,
                            **retried_arguments,
                        )
                        payload = {
                            "accepted": True,
                            "taskId": task.task_id,
                            "status": task.status,
                        }
                    else:
                        payload = self.runtime.invoke(session_id, tool.capability_name, **retried_arguments)
                except Exception as exc_retry:
                    # Kept for `detail` below: the classification comes from the
                    # original error, so this is the only place the retry's own
                    # failure stays visible.
                    retry_error = exc_retry
                    retried_arguments = None
            if retried_arguments is None:
                if retry_error is not None:
                    # A retry that fails for a reason of its own outranks the
                    # first attempt: an upstream outage must not be reported as
                    # the bad symbol the first error looked like. Only where the
                    # retry's error is classified and must surface — an
                    # unclassifiable one still yields the original verdict.
                    retry_disposition = self._classify_tool_error(tool, resolved_arguments, retry_error)
                    if retry_disposition is not None and retry_disposition.expose_to_user:
                        raise retry_error
                disposition = self._classify_tool_error(tool, resolved_arguments, exc)
                if disposition is None or disposition.expose_to_user:
                    raise
                return TerraFinToolInvocationResult(
                    tool_name=tool.name,
                    capability_name=tool.capability_name,
                    session_id=session_id,
                    execution_mode=tool.execution_mode,
                    payload={
                        "accepted": False,
                        "error": {
                            "code": disposition.code,
                            "message": disposition.message,
                            "detail": str(exc) if retry_error is None else f"{exc} | retry: {retry_error}",
                            "retryable": disposition.retryable,
                            "modelHint": disposition.model_hint,
                        },
                    },
                    task=None,
                    is_error=True,
                    retryable=disposition.retryable,
                    error_code=disposition.code,
                    error_message=disposition.message,
                )
        return TerraFinToolInvocationResult(
            tool_name=tool.name,
            capability_name=tool.capability_name,
            session_id=session_id,
            execution_mode=tool.execution_mode,
            payload=payload,
            task=task,
        )

    def _get_tool_for_session(self, session_id: str, tool_name: str) -> TerraFinToolDefinition:
        tools = {tool.name: tool for tool in self.list_tools_for_session(session_id)}
        try:
            return tools[tool_name]
        except KeyError as exc:
            raise KeyError(f"Unknown TerraFin hosted tool '{tool_name}' for session '{session_id}'.") from exc

    def _tools_for_definition(self, definition: TerraFinAgentDefinition) -> tuple[TerraFinToolDefinition, ...]:
        tools: list[TerraFinToolDefinition] = []
        for capability in self.runtime.capability_registry.list():
            if not definition.allows(capability.name):
                continue
            if capability.name == "open_chart" and not definition.chart_access:
                continue
            if capability.name in MEMORY_TOOL_NAMES and not agent_memory_enabled():
                continue
            # MarketState is written by the newsletter job and manual HTTP only; the model reads it.
            if capability.name == "put_market_state":
                continue
            if capability.name in _deepresearch_tool_names() and not _deepresearch_enabled():
                continue
            # A `background_only` capability must never be invokable inline by
            # the model (it would block the conversation); expose only the
            # `start_<cap>_task` variant.
            if not capability.background_only:
                tools.append(self._build_tool_definition(capability, execution_mode="invoke"))
            if definition.allow_background_tasks and capability.backgroundable:
                tools.append(self._build_tool_definition(capability, execution_mode="task"))
        tools.append(self._build_current_view_context_tool())
        tools.append(self._build_read_tool_result_tool())
        # Persona-consult tools — only the user-facing orchestrator gets
        # them. Persona subagents themselves (hiddenInternal guru roles)
        # must not recurse through consult_* onto each other, so they are
        # filtered out by `is_internal_agent_definition`.
        if not is_internal_agent_definition(definition):
            # Hidden persona sessions have no user to answer.
            tools.append(self._build_ask_user_tool())
            tools.append(self._build_consult_warren_buffett_tool())
            tools.append(self._build_consult_howard_marks_tool())
            tools.append(self._build_consult_stanley_druckenmiller_tool())
        return tuple(tools)

    def _build_consult_warren_buffett_tool(self) -> TerraFinToolDefinition:
        contract = get_hosted_tool_contract("consult_warren_buffett")
        return TerraFinToolDefinition(
            name="consult_warren_buffett",
            capability_name="consult_warren_buffett",
            description=(
                "Consult the hidden Warren Buffett subagent for a business-quality / "
                "long-term-ownership lens. Best when the user asks about moats, "
                "competitive advantage, earnings power, capital allocation, intrinsic "
                "value under conservative assumptions, or whether a business is worth "
                "owning for the long run. Pass the specific question as `question`. "
                "Returns a structured memo with stance, confidence (0-100, "
                "self-reported by the persona agent based on evidence quality), "
                "thesis, key_evidence, risks, open_questions, citations. "
                "Call this alongside `consult_howard_marks` or "
                "`consult_stanley_druckenmiller` when the user explicitly asks for "
                "multiple investor perspectives."
            ),
            input_schema=contract["input_schema"],
            execution_mode="invoke",
            side_effecting=False,
            metadata={
                "backgroundable": False,
                "capabilityName": "consult_warren_buffett",
                "contractVersion": HOSTED_TOOL_CONTRACT_VERSION,
                "responseModel": contract["response_model"],
            },
        )

    def _build_consult_howard_marks_tool(self) -> TerraFinToolDefinition:
        contract = get_hosted_tool_contract("consult_howard_marks")
        return TerraFinToolDefinition(
            name="consult_howard_marks",
            capability_name="consult_howard_marks",
            description=(
                "Consult the hidden Howard Marks subagent for a cycle / "
                "risk-premium / second-level-thinking lens. Best when the user asks "
                "about downside risk, what's priced in, cycle position, bear cases, "
                "valuation sensitivity, or whether the market is complacent. "
                "Returns a structured memo (same schema as `consult_warren_buffett`). "
                "Complementary to Buffett for quality vs. price tension."
            ),
            input_schema=contract["input_schema"],
            execution_mode="invoke",
            side_effecting=False,
            metadata={
                "backgroundable": False,
                "capabilityName": "consult_howard_marks",
                "contractVersion": HOSTED_TOOL_CONTRACT_VERSION,
                "responseModel": contract["response_model"],
            },
        )

    def _build_consult_stanley_druckenmiller_tool(self) -> TerraFinToolDefinition:
        contract = get_hosted_tool_contract("consult_stanley_druckenmiller")
        return TerraFinToolDefinition(
            name="consult_stanley_druckenmiller",
            capability_name="consult_stanley_druckenmiller",
            description=(
                "Consult the hidden Stanley Druckenmiller subagent for a macro / "
                "liquidity / regime / momentum lens. Best when the user asks about "
                "Fed policy impact, rates higher-for-longer, risk-on/off regime, "
                "liquidity conditions, currency or commodity backdrop, or when an "
                "asset's fate depends more on the macro tape than on its own "
                "fundamentals. Returns a structured memo (same schema)."
            ),
            input_schema=contract["input_schema"],
            execution_mode="invoke",
            side_effecting=False,
            metadata={
                "backgroundable": False,
                "capabilityName": "consult_stanley_druckenmiller",
                "contractVersion": HOSTED_TOOL_CONTRACT_VERSION,
                "responseModel": contract["response_model"],
            },
        )

    def _preflight_argument_schema(
        self,
        tool: TerraFinToolDefinition,
        session_id: str,
        arguments: Mapping[str, Any],
    ) -> tuple[TerraFinToolInvocationResult | None, dict[str, Any]]:
        """Reject arguments the tool's declared schema does not allow.

        Returns `(rejection_or_None, arguments_to_dispatch)`; the second element
        carries the validator's narrowing (see `validate_tool_arguments`) and must
        be what the caller dispatches.

        Without this the schema is decoration: dispatch went straight to
        `capability.handler(**kwargs)`, so `additionalProperties: False` enforced
        nothing and a handler's undeclared parameters stayed reachable. The
        clearest case is `valuation`, whose hidden `base_growth_pct` /
        `terminal_growth_pct` / `beta` let a caller tilt a valuation toward a
        conclusion it already held.

        Keyed on `capability_name`, not `name`: a backgroundable capability is also
        exposed as `start_<capability>_task`, which is not a `HOSTED_TOOL_CONTRACTS`
        key, so keying on `name` made all 24 task variants validate vacuously —
        including `start_valuation_task`, leaving the tilt parameters reachable by
        the one path this check exists to close. `_build_tool_definition` hands the
        task variant the capability's own `input_schema`, so the model is shown the
        contract validated here.

        Only the agent surface is constrained. Internal Python callers keep the
        full signature, which is the intent — a route or a controller is trusted
        to choose inputs deliberately. `start_task`'s own `description` kwarg is
        not in any contract, so a model that passes it is rejected; that matches
        the `additionalProperties: false` schema the task tool advertises.
        """
        try:
            problems, normalized = validate_tool_arguments(tool.capability_name, arguments)
        except Exception as exc:
            # A validator fault comes back to the model as a retryable argument
            # error. Escaping `run_tool` would abort the whole turn.
            problems, normalized = [f"arguments could not be validated: {exc}"], dict(arguments)
        if not problems:
            return None, normalized

        message = f"Invalid arguments for {tool.name}: " + "; ".join(problems)
        return TerraFinToolInvocationResult(
            tool_name=tool.name,  # the name the model called, not the capability
            capability_name=tool.capability_name,
            session_id=session_id,
            execution_mode=tool.execution_mode,
            payload={
                "accepted": False,
                "error": {
                    "code": "tool_invalid_arguments",
                    "message": message,
                    "detail": problems,
                    "retryable": True,
                    "modelHint": (
                        "Retry with only the arguments this tool declares, using the types and "
                        "ranges in its schema. Parameters that are not in the schema are not "
                        "available through the tool surface, even if a related HTTP route or "
                        "Python method accepts them."
                    ),
                },
            },
            task=None,
            is_error=True,
            retryable=True,
            error_code="tool_invalid_arguments",
            error_message=message,
        ), normalized

    def _preflight_tool_misuse(
        self,
        tool: TerraFinToolDefinition,
        session_id: str,
        arguments: Mapping[str, Any],
    ) -> TerraFinToolInvocationResult | None:
        if tool.name == ASK_USER_TOOL_NAME:
            # The schema checks the raw options. Trimming and dropping repeats can leave fewer.
            asked = _ask_user_payload(arguments)
            if asked["question"] and len(asked["options"]) >= 2:
                return None
            message = "ask_user needs a non-blank question and at least 2 different options."
            return TerraFinToolInvocationResult(
                tool_name=tool.name,
                capability_name=tool.capability_name,
                session_id=session_id,
                execution_mode=tool.execution_mode,
                payload={
                    "accepted": False,
                    "error": {
                        "code": "tool_invalid_arguments",
                        "message": message,
                        "detail": {"question": asked["question"], "options": asked["options"]},
                        "retryable": True,
                        "modelHint": "Retry with a question and 2 to 4 distinct, non-blank options.",
                    },
                },
                task=None,
                is_error=True,
                retryable=True,
                error_code="tool_invalid_arguments",
                error_message=message,
            )
        business_only_tools = {"company_info", "earnings", "financials", "fundamental_screen", "growth_series"}
        if tool.capability_name not in business_only_tools:
            return None

        requested_value = _optional_string(arguments.get("ticker")) or _optional_string(arguments.get("name"))
        if not _looks_like_equity_index_or_etf(requested_value):
            return None

        message = (
            "This tool expects an operating-business ticker, not a broad equity benchmark or ETF shell. "
            "Use market_snapshot, market_data, risk_profile, or valuation for SPY/QQQ/DIA/VT-style market questions."
        )
        return TerraFinToolInvocationResult(
            tool_name=tool.name,
            capability_name=tool.capability_name,
            session_id=session_id,
            execution_mode=tool.execution_mode,
            payload={
                "accepted": False,
                "error": {
                    "code": "tool_wrong_equity_benchmark_analysis",
                    "message": message,
                    "detail": requested_value,
                    "retryable": True,
                    "modelHint": (
                        "Do not use company_info, earnings, financials, fundamental_screen, or growth_series on SPY, QQQ, DIA, VT, "
                        "or similar market-benchmark ETFs. Retry with market_snapshot, market_data, risk_profile, "
                        "or valuation depending on the question."
                    ),
                },
            },
            task=None,
            is_error=True,
            retryable=True,
            error_code="tool_wrong_equity_benchmark_analysis",
            error_message=message,
        )

    def _build_tool_definition(
        self,
        capability: TerraFinCapability,
        *,
        execution_mode: ToolExecutionMode,
    ) -> TerraFinToolDefinition:
        contract = get_hosted_tool_contract(capability.name)
        description = capability.description
        tool_name = capability.name
        if execution_mode == "task":
            tool_name = f"start_{capability.name}_task"
            if capability.background_only:
                description = (
                    f"Start the background TerraFin task for: {capability.description} "
                    "This runs asynchronously and is the ONLY way to invoke this "
                    "capability — there is no synchronous variant. Call this tool to "
                    "kick off the run, then keep the conversation going; the result is "
                    "delivered when the task completes. Do NOT wait inline."
                )
            else:
                description = f"Start a background TerraFin task for: {capability.description}"

        return TerraFinToolDefinition(
            name=tool_name,
            capability_name=capability.name,
            description=description,
            input_schema=contract["input_schema"],
            execution_mode=execution_mode,
            side_effecting=capability.side_effecting or execution_mode == "task",
            metadata={
                "backgroundable": capability.backgroundable,
                "capabilityName": capability.name,
                "contractVersion": HOSTED_TOOL_CONTRACT_VERSION,
                "responseModel": contract["response_model"],
            },
        )

    def _build_current_view_context_tool(self) -> TerraFinToolDefinition:
        contract = get_hosted_tool_contract("current_view_context")
        return TerraFinToolDefinition(
            name="current_view_context",
            capability_name="current_view_context",
            description=(
                "Read the user's current TerraFin page/view context. This is your ground-truth "
                "channel for what the user is actually looking at — the UI publishes the live "
                "ticker, filing, chart selection, and other on-screen entities here. Call this "
                "tool BEFORE asking the user to name a ticker or filing whenever their message "
                "refers to an entity deictically or implicitly (in any language) instead of "
                "naming it. Assume the user has a relevant page open until the tool tells you "
                "otherwise; asking 'which ticker?' when the answer is already in the view is a "
                "failure mode.\n"
                "If the user is viewing a SEC filing, `selection` will carry "
                "`{ticker, form, accession, primaryDocument, sectionSlug, sectionTitle, "
                "sectionExcerpt, documentUrl, indexUrl}`. Key rules:\n"
                "1. USE `selection.accession` AND `selection.primaryDocument` DIRECTLY (don't "
                "call `sec_filings` first) — the filing the user is viewing is already identified. "
                "But the `selection.sectionSlug` may be stale relative to the filing's current TOC "
                "(the browser cached it earlier). So the correct workflow when user asks about the "
                "in-view filing:\n"
                "   a. Call `sec_filing_document(ticker=selection.ticker, accession=selection.accession, "
                "primaryDocument=selection.primaryDocument, form=selection.form)` FIRST to get the "
                "current TOC.\n"
                "   b. Pick a `sectionSlug` from that TOC that matches the user's question. For "
                "earnings / revenue / MD&A / financial statements in a 10-K, prefer the LARGEST slug "
                "in Part II — 10-K parsers sometimes leave MD&A and Financial Statements inside an "
                "oversized neighbor slug (e.g. `item-6-reserved` with 200 KB of body).\n"
                "   c. Call `sec_filing_section(...)` with the TOC-sourced slug.\n"
                "If `selection.sectionSlug` exists AND the user's question is scoped to that exact "
                "section, you MAY skip step (a) and pass `selection.sectionSlug` directly — but on "
                "a 'section not found' error, always fall back to the TOC workflow above.\n"
                "2. The excerpt is only ~4 KB, usually a small slice of a much larger section "
                "(Item 1 Business in a 10-K is typically 100-200 KB). For any substantive question — "
                "business model, operations, strategy, risk factors, segment descriptions, etc. — "
                "ALWAYS call `sec_filing_section` to get the full body before answering. Writing a "
                "two-sentence summary off the excerpt alone is a UX failure.\n"
                "3. `documentUrl` and `indexUrl` are citation links, NOT places to send the user — "
                "they are ALREADY reading this filing in TerraFin's reader. Do NOT write 'you can "
                "view the filing here' or 'open on EDGAR for details' as a tail to your answer. "
                "Only mention an external link if the user explicitly asks for the source URL.\n"
                "4. Cross-filing pivots: if the user asks about content that lives in a *different* "
                "filing than the one in view (e.g. they're on a 10-Q but ask 'what is their business' — "
                "Item 1 Business is a 10-K section, not a 10-Q section), call `sec_filings(ticker)` "
                "ONCE to get the response, then read `filings_response.latestByForm['10-K']` to get "
                "the target filing's accession + primaryDocument directly. Do NOT scan the "
                "chronological `filings` array — 8-Ks cluster at the top and hide the 10-K/10-Q."
            ),
            input_schema=contract["input_schema"],
            execution_mode="invoke",
            side_effecting=False,
            metadata={
                "backgroundable": False,
                "capabilityName": "current_view_context",
                "contractVersion": HOSTED_TOOL_CONTRACT_VERSION,
                "responseModel": contract["response_model"],
            },
        )

    def _build_ask_user_tool(self) -> TerraFinToolDefinition:
        contract = get_hosted_tool_contract(ASK_USER_TOOL_NAME)
        return TerraFinToolDefinition(
            name=ASK_USER_TOOL_NAME,
            capability_name=ASK_USER_TOOL_NAME,
            description=(
                "Ask the user one question with 2 to 4 short options, shown as buttons under your "
                "question. The user can also type their own answer. Calling it ENDS YOUR TURN: no "
                "further step runs, and the answer arrives as the user's next message. Use it when "
                "the user must choose and the choice changes what you do next, such as whether to "
                "start a slow deep research run. Do not use it for a fact you can look up, or to "
                "ask which ticker the user means while `current_view_context` can tell you. Write "
                "the question and the options in the user's language. Call it ALONE, as the only "
                "tool call of its step: any other call in the same step runs before the user "
                "answers. Put anything you want to say first in the question."
            ),
            input_schema=contract["input_schema"],
            execution_mode="invoke",
            side_effecting=False,
            metadata={
                "backgroundable": False,
                "capabilityName": ASK_USER_TOOL_NAME,
                "contractVersion": HOSTED_TOOL_CONTRACT_VERSION,
                "responseModel": contract["response_model"],
            },
        )

    def _build_read_tool_result_tool(self) -> TerraFinToolDefinition:
        contract = get_hosted_tool_contract(READ_TOOL_RESULT_TOOL_NAME)
        return TerraFinToolDefinition(
            name=READ_TOOL_RESULT_TOOL_NAME,
            capability_name=READ_TOOL_RESULT_TOOL_NAME,
            description=(
                "Read the full text of an earlier tool result in this conversation. A result "
                "that was cut to fit the prompt ends with `[full result: call_id=..., N chars; "
                "read_tool_result(call_id, offset, limit)]`. Pass that call_id to get the exact "
                "characters from `offset`, up to `limit` (default 8000). A background task's "
                "completion note names its full report as `read_tool_result(task_id=...)`: pass "
                "that task_id instead of a call_id. `nextOffset` is where the next slice starts, "
                "or null at the end. Use it before quoting a filing or citing a figure that the "
                "cut result or the note no longer shows."
            ),
            input_schema=contract["input_schema"],
            execution_mode="invoke",
            side_effecting=False,
            metadata={
                "backgroundable": False,
                "capabilityName": READ_TOOL_RESULT_TOOL_NAME,
                "contractVersion": HOSTED_TOOL_CONTRACT_VERSION,
                "responseModel": contract["response_model"],
            },
        )

    def _repair_retryable_arguments(
        self,
        tool: TerraFinToolDefinition,
        arguments: Mapping[str, Any],
        error: Exception,
    ) -> dict[str, Any] | None:
        message = str(error or "")
        if not any(
            marker in message
            for marker in (
                "Invalid ticker:",
                "No data found for",
                "Unknown macro instrument:",
            )
        ):
            return None

        repaired = dict(arguments)
        if "name" in repaired:
            value = _optional_string(repaired.get("name"))
            if tool.name == "macro_focus":
                fixed = _repair_macro_focus_name(value)
            else:
                fixed = _repair_symbol_or_name(value, allow_macro=True)
            if fixed and fixed != value:
                repaired["name"] = fixed
                return repaired
        if "ticker" in repaired:
            value = _optional_string(repaired.get("ticker"))
            fixed = _repair_symbol_or_name(value, allow_macro=False)
            if fixed and fixed != value:
                repaired["ticker"] = fixed
                return repaired
        return None

    def _classify_tool_error(
        self,
        tool: TerraFinToolDefinition,
        arguments: Mapping[str, Any],
        error: Exception,
    ) -> _ToolErrorDisposition | None:
        message = str(error or "").strip()
        lowered = message.lower()

        # Type beats substring. A transient market-data failure carries whatever
        # text the upstream client happened to emit, which can contain "429" or
        # "rate limit" and would otherwise be misfiled below as a non-retryable
        # auth/quota error. It is exactly the retryable case.
        from TerraFin.data.providers.market.yfinance import TransientMarketDataError

        if isinstance(error, TransientMarketDataError):
            return _ToolErrorDisposition(
                code="upstream_transient_error",
                message=message or "The market-data source is temporarily unavailable.",
                retryable=True,
                expose_to_user=True,
            )

        fatal_markers = (
            "rate limit",
            "quota",
            "too many requests",
            "api key",
            "invalid api key",
            "authentication",
            "unauthorized",
            "forbidden",
            "credential",
            "401",
            "403",
            "429",
        )
        if any(marker in lowered for marker in fatal_markers):
            return _ToolErrorDisposition(
                code="upstream_auth_or_quota_error",
                message=message or "The upstream API rejected the request.",
                retryable=False,
                expose_to_user=True,
            )

        # Missing section slug on `sec_filing_section` — the service
        # layer raises LookupError with a full slug list + explicit
        # retry instructions, but without this classifier branch the
        # error bubbles up with no `retryable=True` / `modelHint`
        # signal. The model then paraphrases the error and gives up
        # instead of reissuing the call with a valid slug. Surface it
        # as a retryable tool-input error so the loop retries and the
        # model sees a clear hint. The full slug list from the raised
        # message becomes the `modelHint`.
        if tool.name == "sec_filing_section" and "not found" in lowered and "slug" in lowered:
            requested_slug = _optional_string(arguments.get("sectionSlug"))
            return _ToolErrorDisposition(
                code="sec_filing_section_slug_not_found",
                message=(
                    f"The requested section slug "
                    f"{repr(requested_slug) if requested_slug else 'provided'} "
                    "is not in this filing's TOC. Retry with one of the slugs listed "
                    "in the error body."
                ),
                retryable=True,
                expose_to_user=False,
                model_hint=(
                    "DO NOT tell the user the section doesn't exist. The error body "
                    "contains the full TOC slug list with sizes. Pick ONE slug from "
                    "that list verbatim and call `sec_filing_section` again — "
                    "prefer the largest slug in Part II of a 10-K when the user "
                    "asked about earnings / revenue / MD&A / financial statements, "
                    "because 10-K parsers sometimes leave those sections buried "
                    "inside an oversized neighbor slug. Full error message for "
                    "reference:\n" + message
                ),
            )

        name_value = _optional_string(arguments.get("name"))
        ticker_value = _optional_string(arguments.get("ticker"))
        requested_value = name_value or ticker_value or ""
        generic_phrase = (
            "looks like a descriptive phrase rather than a ticker or supported macro instrument."
            if _looks_like_descriptive_phrase(requested_value)
            else "could not be resolved to a valid ticker or supported macro instrument."
        )

        if tool.name == "macro_focus" and _looks_like_equity_index_or_etf(requested_value):
            return _ToolErrorDisposition(
                code="tool_wrong_market_tool",
                message=(
                    "The requested name looks like an equity index or ETF rather than a macro instrument. "
                    "Use market_snapshot, market_data, risk_profile, or valuation for SPY/QQQ/DIA/VT-style benchmarks."
                ),
                retryable=True,
                expose_to_user=False,
                model_hint=(
                    "Do not call `macro_focus` on SPY, QQQ, DIA, VT, or other equity benchmarks. "
                    "Use `market_snapshot`, `market_data`, `risk_profile`, or `valuation` for equity-index questions. "
                    "Reserve `macro_focus` for macro instruments like VIX, DXY, Fear & Greed, Treasury-10Y, "
                    "Federal Funds Effective Rate, M2, or SOMA."
                ),
            )

        # A memory write the service refuses (not held, not on the watchlist, a bad field) is the model's to handle.
        if tool.name in MEMORY_TOOL_NAMES and tool.side_effecting and isinstance(error, ValueError):
            return _ToolErrorDisposition(
                code="memory_write_refused",
                message=message,
                retryable=False,
                expose_to_user=False,
                model_hint="Nothing was saved. Fix the call if the message says how, otherwise tell the user why: " + message,
            )

        # The 13F lookup takes only a tracked filer's exact name; the error lists them.
        if tool.name == "portfolio" and "unknown guru:" in lowered:
            return _ToolErrorDisposition(
                code="tool_input_resolution_error",
                message="The guru name is not a tracked 13F filer. Retry with one of the names in the error detail.",
                retryable=True,
                expose_to_user=False,
                model_hint=(
                    "Retry `portfolio` only with one name from the list below, verbatim (e.g. 'Warren Buffett'). "
                    "`portfolio` does not hold the user's own holdings. Full error:\n" + message
                ),
            )

        recoverable_markers = (
            "invalid ticker:",
            "no data found for",
            "unknown macro instrument:",
            "unknown instrument:",
            "not found for ticker",
        )
        if any(marker in lowered for marker in recoverable_markers):
            if tool.name == "macro_focus":
                model_hint = (
                    "Retry `macro_focus` only with a supported macro instrument such as VIX, DXY, Fear & Greed, "
                    "Treasury-10Y, Federal Funds Effective Rate, M2, or SOMA. For SPY/QQQ/DIA/VT and other equity "
                    "benchmarks, use `market_snapshot`, `market_data`, or `risk_profile` instead."
                )
            else:
                model_hint = (
                    "If the user is asking about the page they are currently viewing, call "
                    "`current_view_context` first. Otherwise retry with a concrete ticker or supported "
                    "macro instrument instead of a descriptive phrase."
                )
            return _ToolErrorDisposition(
                code="tool_input_resolution_error",
                message=(
                    f"The requested symbol or market name {generic_phrase} "
                    "Retry with a concrete ticker or macro instrument, or inspect the current view first."
                ),
                retryable=True,
                expose_to_user=False,
                model_hint=model_hint,
            )

        validation_markers = (
            "missing required",
            "validation",
            "must be one of",
            "expected ",
        )
        if any(marker in lowered for marker in validation_markers):
            return _ToolErrorDisposition(
                code="tool_input_validation_error",
                message="The tool input was malformed. Retry with corrected arguments.",
                retryable=True,
                expose_to_user=False,
                model_hint="Correct the tool arguments and retry.",
            )
        return None
