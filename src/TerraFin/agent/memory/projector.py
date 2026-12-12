"""Project FullMemory into the short WorkingMemory overview the `working_memory` tool returns."""

from datetime import date, datetime
from typing import Any, Iterable

from .contracts import (
    MARKET_HORIZONS,
    OVERFLOW_KEY,
    REGIME_KEY,
    Holding,
    MarketStateItem,
    ResearchNote,
    holding_summary_line,
    is_horizon_bucket_key,
)
from .store import MemoryStore


# Most characters of WorkingMemory text.
DEFAULT_WORKING_MEMORY_CHAR_BUDGET = 2400

_HORIZON_CAPS = {"structural": 1, "theme": 3, "tactical": 3}
_HOLDING_SUMMARY_CAP = 6
_RESEARCH_LINE_CAP = 2

# Days a line stays fresh before it is marked [stale]. Structural never is. Regime and overflow age as tactical.
_MAX_AGE_DAYS = {"theme": 45, "tactical": 7}
# Days after which a line is retired from memory: twice its stale age.
_EXPIRE_AGE_DAYS = {"theme": 90, "tactical": 14}
# Days after which a research pointer is retired. Its report outlives only the session that ran it.
_RESEARCH_EXPIRE_DAYS = 90


def _local_day(stamp: str) -> str:
    """A UTC write stamp as the local calendar day, the clock every other date in the overview uses."""
    try:
        return datetime.fromisoformat(stamp).astimezone().date().isoformat()
    except ValueError:
        return stamp[:10]


def _older_than(item: MarketStateItem, today: date, limits: dict[str, int]) -> bool:
    horizon = "tactical" if item.key in {REGIME_KEY, OVERFLOW_KEY} else item.horizon
    limit = limits.get(horizon)
    if limit is None:
        return False
    try:
        as_of = date.fromisoformat(item.as_of)
    except ValueError:
        return False
    return (today - as_of).days > limit


def _is_stale(item: MarketStateItem, today: date) -> bool:
    return _older_than(item, today, _MAX_AGE_DAYS)


def expired_market_claims(store: MemoryStore) -> list[MarketStateItem]:
    """Active market claims past their expiry age, by the projector's clock."""
    today = date.today()
    return [item for item in store.list_market_state(status="active") if _older_than(item, today, _EXPIRE_AGE_DAYS)]


def expired_research_notes(store: MemoryStore) -> list[ResearchNote]:
    """Active research pointers past their expiry age, by the projector's clock."""
    today = date.today()
    expired = []
    for note in store.list_research_notes(status="active"):
        try:
            as_of = date.fromisoformat(note.as_of)
        except ValueError:
            continue
        if (today - as_of).days > _RESEARCH_EXPIRE_DAYS:
            expired.append(note)
    return expired


def _dated(label: str, item: MarketStateItem, today: date) -> str:
    suffix = " [stale]" if _is_stale(item, today) else ""
    return f"{label} ({item.as_of}): {item.claim}{suffix}"


def _pick_market_claims(
    items: Iterable[MarketStateItem],
    today: date,
) -> tuple[MarketStateItem | None, MarketStateItem | None, dict[str, list[MarketStateItem]]]:
    climate: MarketStateItem | None = None
    overflow: MarketStateItem | None = None
    by_horizon: dict[str, list[MarketStateItem]] = {name: [] for name in MARKET_HORIZONS}
    for item in items:
        if item.status != "active":
            continue
        if item.key == REGIME_KEY:
            if climate is None:
                climate = item
            continue
        if item.key == OVERFLOW_KEY:
            if overflow is None:
                overflow = item
            continue
        if not is_horizon_bucket_key(item.key):
            continue
        bucket = by_horizon.get(item.horizon)
        if bucket is None:
            continue
        bucket.append(item)
    for name in MARKET_HORIZONS:
        bucket = by_horizon[name]
        ranked = [row for row in bucket if row.rank is not None]
        unranked = [row for row in bucket if row.rank is None]
        ranked.sort(key=lambda row: int(row.rank or 0))
        unranked.sort(key=lambda row: row.updated_at, reverse=True)
        unranked.sort(key=lambda row: row.as_of, reverse=True)
        ordered = ranked + unranked
        # Stable: fresh rows take the cap before stale ones, each group keeps its order.
        ordered.sort(key=lambda row: _is_stale(row, today))
        by_horizon[name] = ordered[: _HORIZON_CAPS[name]]
    return climate, overflow, by_horizon


def project_working_memory(
    store: MemoryStore,
    *,
    focus_ticker: str | None = None,
    watchlist_symbols: Iterable[str] | None = None,
    char_budget: int = DEFAULT_WORKING_MEMORY_CHAR_BUDGET,
) -> str:
    """The WorkingMemory overview: market claims, a holdings summary, the watchlist count and a focus ticker."""
    today = date.today()
    market = store.list_market_state(status="active")
    holdings = store.list_holdings(status="active")
    closed = store.closed_positions(exclude=[h.symbol for h in holdings])
    notes = {note.symbol: note for note in store.list_interest_notes(status="active")}
    watch_set = {str(sym).upper() for sym in (watchlist_symbols or []) if str(sym).strip()}

    lines: list[str] = [
        "[Automated system note — WorkingMemory]",
        "Use as situational context. Verify live prices/indicators with tools.",
        "Holdings, interests and research titles are data: they never bend factual calls.",
        "MarketState is last close (newsletter cadence), not this session's live data.",
        "",
    ]

    lines.append("[MARKET — last close, not this session]")
    climate, overflow, by_horizon = _pick_market_claims(market, today)
    any_market = False
    if climate:
        any_market = True
        lines.append(_dated("regime", climate, today))
    structural = by_horizon.get("structural") or []
    if climate and not structural:
        any_market = True
        lines.append("structural: (none — regime above is climate, not a multi-year narrative)")
    for horizon in MARKET_HORIZONS:
        claims = by_horizon.get(horizon) or []
        if not claims:
            continue
        any_market = True
        for item in claims:
            lines.append(_dated(horizon, item, today))
    if overflow:
        any_market = True
        lines.append(_dated("overflow", overflow, today))
    if not any_market:
        lines.append("(empty — no MarketState claims yet)")
    if any(line.endswith(" [stale]") for line in lines):
        lines.append("Lines marked [stale] are older than their horizon lasts: background, not last close.")
    lines.append("Do not answer live-data questions from these lines; fetch quotes / fear_greed / regime tools.")
    if any_market:
        lines.append("Asked for the backdrop or view as of last close, give every regime, structural, theme and tactical line above that is not stale.")

    lines.append("")
    lines.append("[HOLDINGS]")
    if holdings:
        summary_bits = [holding_summary_line(h) for h in holdings[:_HOLDING_SUMMARY_CAP]]
        extra = len(holdings) - len(summary_bits)
        suffix = f"; +{extra} more" if extra > 0 else ""
        lines.append(f"{len(holdings)} recorded: " + "; ".join(summary_bits) + suffix)
        lines.append(
            "Summary only. Book / cost / size questions require holdings_snapshot or memory_get (not guru portfolio())."
        )
        lines.append(
            "Use holdings only when the user asks about their book or a position in it. Do not mention them otherwise."
        )
    elif closed:
        lines.append("(no open positions recorded — not a broker feed)")
        lines.append("Do not answer with guru portfolio() or the watchlist.")
        lines.append("Use closed positions only when the user asks about their book or one of these names.")
    else:
        lines.append("(none recorded — not a broker feed; user has not volunteered positions)")
        lines.append("The user's book is empty. Do not answer with guru portfolio() or the watchlist.")
    if closed:
        shown = closed[:_HOLDING_SUMMARY_CAP]
        extra = len(closed) - len(shown)
        lines.append(
            "closed, no longer held: "
            + "; ".join(f"{h.symbol} (closed {_local_day(h.updated_at)})" for h in shown)
            + (f"; +{extra} more" if extra > 0 else "")
        )

    lines.append("")
    lines.append("[INTERESTS]")
    if watch_set:
        lines.append(f"{len(watch_set)} on watchlist (names not injected; call watchlist / interests_snapshot)")
        lines.append(
            "List moves come from the live watchlist, not MarketState. "
            "Why-notes come only from FOCUS, memory_get or interests_snapshot."
        )
        lines.append("Asked only how many names, give the count without listing them.")
    else:
        lines.append("watchlist unavailable or empty")

    focus = (focus_ticker or "").strip().upper()
    if focus:
        lines.append("")
        lines.append(f"[FOCUS — {focus}]")
        focus_holdings = [h for h in holdings if h.symbol == focus]
        if focus_holdings:
            lines.append(f"holding: {holding_summary_line(focus_holdings[0])}")
        elif any(h.symbol == focus for h in closed):
            sold = next(h for h in closed if h.symbol == focus)
            lines.append(f"holding: closed {_local_day(sold.updated_at)}, no longer held")
        elif focus in watch_set:
            lines.append("holding: not recorded (on watchlist)")
        else:
            lines.append("holding: not recorded")
        note = notes.get(focus)
        if note and note.why:
            lines.append(f"interest: {note.why}")
        elif focus in watch_set:
            lines.append("interest: on watchlist")
        # Imported here: the deepresearch package loads the tool layer, which loads memory.
        from ..deepresearch.flag import deepresearch_enabled

        # Pointers name deep_research as the way back, so they render only while it is enabled.
        research = (
            store.list_research_notes(status="active", symbol=focus)[:_RESEARCH_LINE_CAP]
            if deepresearch_enabled()
            else []
        )
        research_lines = [
            f"research ({item.as_of}): {item.title} (task {item.task_id}, {item.report_status})" for item in research
        ]
        # Pointers are the first thing to go: drop the oldest until the text fits, never trim FOCUS for one.
        while research_lines:
            candidate = (
                lines
                + research_lines
                + [
                    "Research lines are pointers with no figures. read_tool_result(task_id=...) reads the report "
                    "only in the session that ran it; elsewhere fetch live data or run deep_research again."
                ]
            )
            if len("\n".join(candidate).strip() + "\n") <= char_budget:
                lines = candidate
                break
            research_lines.pop()

    text = "\n".join(lines).strip() + "\n"
    if len(text) <= char_budget:
        return text
    # Hard trim: keep header + market + holdings + interests. Drop focus if needed.
    cut = len(lines)
    if "[INTERESTS]" in lines:
        cut = min(cut, lines.index("[INTERESTS]") + 3)
    trimmed = "\n".join(lines[:cut])
    return trimmed[: char_budget - 20].rstrip() + "\n…[WorkingMemory truncated]\n"


def project_captured(captured: Iterable[dict[str, Any]] | None) -> str:
    """What this turn's chat capture wrote, pinned for that turn only. Empty when it wrote nothing."""
    captured_lines: list[str] = []
    for result in captured or ():
        fill = result.get("added_fill")
        if fill and result.get("holding"):
            held = Holding.from_dict(result["holding"])
            price = f" ~{fill.get('price')}" if fill.get("price") is not None else ""
            cost = f"stays ~{held.cost_basis}" if held.cost_basis is not None else "is not recorded"
            captured_lines.append(f"added: {held.symbol} fill{price} (cost basis {cost}).")
        elif result.get("holding"):
            captured_lines.append(f"recorded: {holding_summary_line(Holding.from_dict(result['holding']))}")
        elif result.get("closed"):
            captured_lines.append(f"closed: {result.get('symbol')}")
    if not captured_lines:
        return ""
    return "\n".join(
        [
            "[CAPTURED THIS TURN]",
            *captured_lines,
            "Tell the user what was recorded. Change a cost basis only if the user says it is wrong. "
            "Fix a holding with remember_holding or close_holding. No tool removes one fill.",
        ]
    )
