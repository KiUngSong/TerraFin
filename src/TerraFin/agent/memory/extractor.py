"""Chat capture: one call per user message, on the chat's own provider and model, reads it in context and
returns the user's own position facts. Anything the extractor misses, the chat model can still write with
`remember_holding` / `close_holding`.
"""

import json
import re
from collections.abc import Callable, Sequence
from concurrent.futures import Future
from dataclasses import dataclass
from threading import Thread
from typing import Any, Literal, get_args


HoldingAction = Literal["remember", "add", "correct", "close"]

_SYMBOL = re.compile(r"[A-Z]{1,5}(?:\.[A-Z])?")
_COST = re.compile(r"\d+(?:\.\d+)?")
_SIZES = frozenset({"core", "satellite", "small", "hedge", "short"})
_SHARES = re.compile(r"(\d+) shares?")
_ACTIONS = frozenset(get_args(HoldingAction))
# Cash and currencies, which a model may still list as a holding.
_NOT_STOCK = frozenset({"CASH", "USD", "EUR", "KRW", "JPY", "GBP", "CNY"})
_TIMEOUT_SECONDS = 8.0
# A longer message is a paste (a filing, an article), which capture does not read.
_MAX_MESSAGE_CHARS = 4000

_PROMPT = """You record a user's own stock positions from one chat message. Reply with JSON only:
{{"facts": [{{"symbol": "...", "action": "...", "cost_basis": "..." or null, "size_hint": "..." or null}}]}}

Record only trades or holdings the user ("I" or "we") states as done, or as held now. A statement beside a \
question still counts. Record nothing for:
- a question, plan, wish, hypothetical, rating, recommendation or quote. "my X" inside a question ("Should I add \
to my X?", "Is my X too big?") states no trade or holding;
- someone else's trade or cost ("버핏 NVDA 평단 150", "my friend said: ...");
- a hedge on whether they hold it at all ("I think I own X", "maybe I bought X"); a hedge on a detail still records \
the trade and its price ("I'd say I bought X at N", "if I remember right");
- a retraction ("forget I hold X", "never mind X");
- a trade dated to an earlier year ("back in 2020 I sold X").

action, one per name:
- "close": the user sold or exited the whole position, whether or not it is in the held list. A buy then a full sell \
of the same name in one message is "close"; a sell then a buy back is "remember". A partial sell, a trim, or any options trade is no fact.
- "add": a further buy of a name: "bought more", "added", "another N shares", "N more".
- "correct": the user states or corrects the cost they hold the position at: "my cost (basis) is N", "평단은 N", \
"I hold/own X at N", "not N, it's M", or a message that opens with "Actually"/"No wait" to correct an earlier cost.
- "remember": any other buy or holding, including a name sold and bought back. A buy whose price the user fixes in \
the same message ("at 120, no wait, 125") is one buy at the fixed price.

symbol: the US ticker in capitals. Map company names (엔비디아, Nvidia → NVDA; Apple → AAPL). Skip cash, currencies, \
themes and names you cannot map with confidence.
cost_basis: the price per share as digits, or null. A cost or buy stated without a name belongs to the only held \
name, when exactly one is held.
size_hint: "core", "satellite", "small", "hedge", "short", "<N> shares", or null.
Reply {{"facts": []}} when nothing applies.

Held now: {held}
Message: {message}"""


@dataclass(frozen=True, slots=True)
class HoldingUtterance:
    symbol: str
    action: HoldingAction
    cost_basis: str | None = None
    size_hint: str | None = None


# A prompt in, the model's raw reply out.
Complete = Callable[[str], str]


def extract_holdings(text: str, held: Sequence[tuple[str, str | None]], complete: Complete) -> list[HoldingUtterance]:
    """The facts the model reads in `text`, given the held (symbol, cost) pairs. Invalid entries are dropped."""
    message = str(text or "").strip()
    if not message or len(message) > _MAX_MESSAGE_CHARS:
        return []
    held_line = ", ".join(f"{symbol} (cost {cost})" if cost else symbol for symbol, cost in held) or "nothing"
    reply = complete(_PROMPT.format(held=held_line, message=message))
    return parse_facts(reply)


def parse_facts(reply: str) -> list[HoldingUtterance]:
    """The valid facts in a model reply: one per symbol, the last one winning."""
    start, end = reply.find("{"), reply.rfind("}")
    if start == -1 or end <= start:
        return []
    try:
        facts = json.loads(reply[start : end + 1]).get("facts")
    except (ValueError, AttributeError):
        return []
    out: dict[str, HoldingUtterance] = {}
    for fact in facts if isinstance(facts, list) else ():
        if not isinstance(fact, dict):
            continue
        symbol = str(fact.get("symbol") or "").strip().upper().lstrip("$")
        action = str(fact.get("action") or "").strip().lower()
        if not _SYMBOL.fullmatch(symbol) or symbol in _NOT_STOCK or action not in _ACTIONS:
            continue
        cost = str(fact.get("cost_basis") or "").replace(",", "").replace("$", "").strip() or None
        if cost is not None and not _COST.fullmatch(cost):
            cost = None
        size = " ".join(str(fact.get("size_hint") or "").replace(",", "").lower().split()) or None
        if size is not None and size not in _SIZES:
            shares = _SHARES.fullmatch(size)
            count = int(shares.group(1)) if shares else None
            size = None if count is None else "1 share" if count == 1 else f"{count} shares"
        out[symbol] = HoldingUtterance(symbol=symbol, action=action, cost_basis=cost, size_hint=size)  # type: ignore[arg-type]
    return list(out.values())


def session_complete(model_client: Any = None, agent: Any = None, session: Any = None) -> Complete:
    """Capture's model call through the chat's own model client, on `session`'s provider and model.

    With no client, the product's default model. With no session, the client's default. A call that
    passes `_TIMEOUT_SECONDS` raises `TimeoutError`.
    """
    from ..contracts.conversation import TerraFinConversationMessage, TerraFinHostedConversation, make_text_block
    from ..contracts.conversation_state import RUNTIME_MODEL_METADATA_KEY
    from ..contracts.definitions import DEFAULT_HOSTED_AGENT_NAME, build_default_agent_definition_registry
    from ..runtime.session import TerraFinAgentSession

    if model_client is None:
        from ..models.runtime import TerraFinProviderRoutedModelClient
        from ..service.hosted import build_hosted_model_provider_registry

        registry = build_hosted_model_provider_registry()
        model_client = TerraFinProviderRoutedModelClient(
            registry=registry, default_model=registry.resolve_default_model_ref()
        )
    if agent is None:
        agent = build_default_agent_definition_registry().get(DEFAULT_HOSTED_AGENT_NAME)
    # A scratch session pinned to the chat's model, so the call never touches the chat's own state.
    metadata: dict[str, Any] = {"origin": "memory_capture", "hiddenInternal": True}
    describe = getattr(model_client, "describe_runtime_model", None)
    if describe is not None:
        metadata[RUNTIME_MODEL_METADATA_KEY] = describe(session=session).to_payload()
    parent_id = getattr(session, "session_id", None) or "default"

    def call(prompt: str) -> str:
        scratch = TerraFinAgentSession(session_id=f"memory-capture:{parent_id}", metadata=dict(metadata))
        conversation = TerraFinHostedConversation(session_id=scratch.session_id, agent_name=agent.name)
        message = TerraFinConversationMessage(role="user", content=prompt, blocks=(make_text_block(prompt),))
        turn = model_client.complete(
            agent=agent, session=scratch, conversation=conversation, messages=(message,), tools=()
        )
        return str(turn.assistant_message.content or "") if turn.assistant_message is not None else ""

    def complete(prompt: str) -> str:
        # Its own thread, so a hung provider holds up no other capture. A late reply is dropped.
        future: Future[str] = Future()

        def run() -> None:
            try:
                future.set_result(call(prompt))
            except BaseException as exc:  # noqa: BLE001 - re-raised in the waiting turn
                future.set_exception(exc)

        Thread(target=run, name="memory-capture", daemon=True).start()
        return future.result(timeout=_TIMEOUT_SECONDS)

    return complete
