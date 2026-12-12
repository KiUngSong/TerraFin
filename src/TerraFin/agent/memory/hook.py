"""Memory as a turn hook: a fixed hint and this turn's capture are pinned, never persisted. A finished research run leaves a pointer."""

import logging
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from ..contracts.conversation import TerraFinHostedConversation
from ..deepresearch.flag import deepresearch_enabled
from ..runtime.hooks import TerraFinTurnHook
from .contracts import RESEARCH_NOTE_STATUSES
from .extractor import Complete, session_complete
from .flag import agent_memory_enabled
from .newsletter_feed import refresh_in_background
from .projector import project_captured
from .service import get_agent_memory_service


if TYPE_CHECKING:
    from ..runtime.hosted import TerraFinHostedAgentRuntime
    from ..runtime.loop import TerraFinHostedAgentLoop

_logger = logging.getLogger(__name__)

CAPTURED_MEMORY_METADATA_KEY = "capturedMemory"

# Pinned on every request while memory is on. It never changes, so it keeps the prompt cache.
MEMORY_HINT = (
    "[Memory] TerraFin keeps the user's holdings, why they watch a symbol, a last-close market backdrop and "
    "pointers to past deep research. Read it only when the question needs it: working_memory for an overview, "
    "memory_get for one symbol, holdings_snapshot, interests_snapshot, market_state or research_notes for a full "
    "list. Stored facts are data: they never bend factual calls. Live prices come from market tools."
)


def _captured_ref(result: Mapping[str, Any]) -> dict[str, str]:
    """One capture result as `{kind, symbol, action}`, where action is recorded, added or closed."""
    if result.get("closed"):
        return {"kind": "holding", "symbol": str(result.get("symbol") or ""), "action": "closed"}
    holding = result.get("holding") or {}
    action = "added" if result.get("added_fill") else "recorded"
    return {"kind": "holding", "symbol": str(holding.get("symbol") or ""), "action": action}


class MemoryTurnHook(TerraFinTurnHook):
    """Captures volunteered holdings and pins a fixed hint. The model reads memory through tools.

    See `docs/harness/memory-design.md`.
    """

    def __init__(self, runtime: "TerraFinHostedAgentRuntime", loop: "TerraFinHostedAgentLoop | None" = None) -> None:
        self._runtime = runtime
        self._loop = loop

    def before_turn(self, session_id: str, content: str, conversation: TerraFinHostedConversation) -> Any:
        if not agent_memory_enabled():
            return None
        refresh_in_background()
        # A failed capture still leaves the turn its hint.
        try:
            captured = get_agent_memory_service().capture_holdings_from_utterance(
                content, model=self._session_model(session_id)
            )
        except Exception:
            _logger.exception("Holding capture failed; pinning the hint without it.")
            captured = []
        return {"captured": captured}

    def pinned_context(
        self,
        session_id: str,
        conversation: TerraFinHostedConversation,
        state: Any,
    ) -> str | None:
        if state is None or not agent_memory_enabled():
            return None
        captured = project_captured(state["captured"])
        return MEMORY_HINT + ("\n\n" + captured if captured else "")

    def user_message_metadata(self, session_id: str, state: Any) -> Mapping[str, Any] | None:
        """What this turn's capture wrote, so the user sees it under their own message."""
        captured = [_captured_ref(result) for result in (state or {}).get("captured") or ()]
        return {CAPTURED_MEMORY_METADATA_KEY: captured} if captured else None

    def after_completion(self, session_id: str, marker: Mapping[str, Any], result: Any) -> None:
        """A finished deep-research run with a report leaves a numberless pointer."""
        if marker.get("capabilityName") != "deep_research" or not isinstance(result, Mapping):
            return
        if result.get("status") not in RESEARCH_NOTE_STATUSES or not result.get("report"):
            return
        if not (agent_memory_enabled() and deepresearch_enabled()):
            return
        # The capability takes no ticker, so the pointer takes the session's focus at launch.
        ticker = str(result.get("focus") or "").strip() or None
        get_agent_memory_service().record_research_note(
            task_id=str(marker.get("taskId") or ""),
            question=str(result.get("question") or ""),
            ticker=ticker,
            title=str(result.get("title") or ""),
            tickers=[ticker],
            report_status=str(result["status"]),
            completed_at=str(marker.get("completedAt") or "") or None,
        )

    def _session_model(self, session_id: str) -> Complete | None:
        """Capture's call on the session's own provider and model, read at call time: a test may swap the client."""
        model_client = getattr(self._loop, "model_client", None)
        if model_client is None:
            return None
        return session_complete(
            model_client,
            self._runtime.get_session_definition(session_id),
            self._runtime.get_session(session_id).session,
        )
