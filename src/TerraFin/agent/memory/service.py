"""Facade over MemoryStore and the WorkingMemory projection."""

import os
from datetime import date, datetime
from pathlib import Path
from threading import Lock
from typing import Any

from TerraFin.env import resolve_state_dir

from .contracts import (
    ADD_ON_CAP,
    MARKET_HORIZONS,
    RESEARCH_TITLE_CAP,
    SIDECAR_HORIZONS,
    EvidenceRef,
    Holding,
    InterestNote,
    MarketHorizon,
    MarketStateItem,
    ResearchNote,
    as_of_day,
    is_live_data_key,
    numberless,
    optional_int,
    research_question_hash,
)
from .extractor import Complete, HoldingUtterance, extract_holdings
from .projector import expired_market_claims, expired_research_notes, project_working_memory
from .store import MemoryStore


_MEMORY_SERVICE: "AgentMemoryService | None" = None
_MEMORY_SERVICE_LOCK = Lock()


def _is_short(size_hint: str | None) -> bool:
    return size_hint == "short"


def _same_price(given: str | float | int | None, other: str | float | int | None) -> bool:
    """Equal after rounding both to the given price's decimals ("180" equals "180.17")."""
    if given is None or other is None:
        return False
    text = str(given).strip()
    decimals = len(text.split(".", 1)[1]) if "." in text else 0
    try:
        return round(float(text), decimals) == round(float(str(other).strip()), decimals)
    except ValueError:
        return text == str(other).strip()


def _clean_cost(cost: str | float | int | None) -> str | float | int | None:
    """Drop the "~" the overview prints, a "$" and thousands commas from a model-passed cost."""
    if isinstance(cost, str):
        return cost.strip().lstrip("~≈$ ").replace(",", "") or None
    return cost


def default_memory_db_path() -> Path:
    override = os.environ.get("TERRAFIN_AGENT_MEMORY_DB_PATH", "").strip()
    if override:
        return Path(override)
    session_db = os.environ.get("TERRAFIN_AGENT_SESSION_DB_PATH", "").strip()
    if session_db:
        return Path(session_db).with_name("agent_memory.sqlite3")
    return resolve_state_dir() / "agent_memory.sqlite3"


class AgentMemoryService:
    def __init__(self, store: MemoryStore | None = None, *, capture_model: Complete | None = None) -> None:
        self.store = store or MemoryStore(default_memory_db_path())
        # A capture model given here (tests, the bench) wins over the chat session's own.
        self.capture_model: Complete | None = capture_model

    def working_memory_text(
        self,
        *,
        focus_ticker: str | None = None,
        watchlist_symbols: list[str] | None = None,
    ) -> str:
        self._retire_expired()
        return project_working_memory(
            self.store,
            focus_ticker=focus_ticker,
            watchlist_symbols=watchlist_symbols,
        )

    def put_market_state(
        self,
        *,
        horizon: MarketHorizon,
        key: str,
        claim: str,
        as_of: str | None = None,
        source: str = "manual",
        evidence: list[dict[str, str]] | None = None,
        rank: int | None = None,
    ) -> dict[str, Any]:
        if is_live_data_key(key):
            raise ValueError(
                f"MarketState key '{key.strip()}' is live data (a quote or indicator reading); "
                "fetch it with a market tool instead of storing it."
            )
        key = key.strip()
        if key in SIDECAR_HORIZONS and horizon != SIDECAR_HORIZONS[key]:
            raise ValueError(f"MarketState key '{key}' lives in horizon '{SIDECAR_HORIZONS[key]}', not '{horizon}'.")
        refs = [EvidenceRef(ref=str(item.get("ref") or ""), quote=item.get("quote")) for item in (evidence or [])]
        with self.store.batch():
            if rank is None and source == "manual":
                # The manual route takes no rank, so a manual fix keeps the replaced row's rank and overview slot.
                active = [i for i in self.store.list_market_state(status="active", horizon=horizon) if i.key == key]
                rank = active[0].rank if active else None
            item = MarketStateItem(
                horizon=horizon,  # type: ignore[arg-type]
                key=key,
                claim=claim.strip(),
                as_of=date.fromisoformat(as_of_day(as_of)).isoformat(),
                source=source,  # type: ignore[arg-type]
                evidence=refs,
                rank=optional_int(rank),
            )
            saved = self.store.put_market_state(item)
        return {"item": saved.to_dict()}

    def remember_holding(
        self,
        *,
        symbol: str,
        cost_basis: str | float | int | None = None,
        size_hint: str | None = None,
        as_of: str | None = None,
        source: str = "user_stated",
        clear_cost: bool = False,
        add_on: bool = False,
    ) -> dict[str, Any]:
        """The explicit set path: cost_basis is set as passed. None keeps it, unless clear_cost. add_on records a fill."""
        symbol_u = symbol.strip().upper()
        cost_basis = _clean_cost(cost_basis)
        size_hint = (size_hint or "").strip() or None
        if add_on:
            return self._remember_add_on(symbol_u, cost_basis, size_hint, clear_cost=clear_cost)
        with self.store.batch():
            active = next(iter(self.store.list_holdings(status="active", symbol=symbol_u)), None)
            if cost_basis is None and active is not None and not clear_cost:
                cost_basis = active.cost_basis
            if size_hint is None and active is not None:
                size_hint = active.size_hint
            holding = Holding(
                symbol=symbol_u,
                cost_basis=None if clear_cost else cost_basis,
                size_hint=size_hint,
                as_of=as_of_day(as_of),
                source=source,  # type: ignore[arg-type]
                add_ons=list(active.add_ons) if active else [],
            )
            saved = self.store.put_holding(holding)
        return {"holding": saved.to_dict()}

    def _remember_add_on(
        self, symbol: str, price: str | None, size_hint: str | None, *, clear_cost: bool
    ) -> dict[str, Any]:
        """A fill on a held name, as capture records one: the first cost stays, a repeated fill writes nothing."""
        if clear_cost:
            raise ValueError("add_on and clear_cost do not combine")
        with self.store.batch():
            active = next(iter(self.store.list_holdings(status="active", symbol=symbol)), None)
            if active is None:
                raise ValueError(f"{symbol} is not held. Record it without add_on.")
            item = HoldingUtterance(symbol=symbol, action="add", cost_basis=price, size_hint=size_hint)
            result = self._capture_add_on(item, active)
        return {
            "holding": result["holding"] if result else active.to_dict(),
            "added_fill": (result or {}).get("added_fill"),
        }

    def close_holding(self, *, symbol: str, forget: bool = False) -> dict[str, Any]:
        """Close the symbol. Forget also hides its closed rows from the overview, snapshots and memory_get."""
        symbol_u = symbol.strip().upper()
        closed, marked = self.store.close_holding(symbol_u, forget=forget)
        out = {"symbol": symbol_u, "closed": closed > 0}
        if forget:
            out["forgotten"] = marked > 0
        return out

    def retire_market_claim(self, *, horizon: str, key: str) -> dict[str, Any]:
        """Retire the active claim for (horizon, key) with no successor. Its content is never rewritten here."""
        if horizon not in MARKET_HORIZONS:
            raise ValueError(f"horizon must be one of {', '.join(MARKET_HORIZONS)}")
        key = key.strip()
        retired = self.store.retire_market_claim(horizon, key)
        return {"horizon": horizon, "key": key, "retired": retired > 0}

    def _retire_expired(self) -> None:
        """Retire market claims and research pointers past their expiry age before anything reads them.

        Checked without a lock first, so a read takes no write lock when nothing
        has expired. Then one transaction, by row id: a fresh row another process writes is never retired."""
        if not expired_market_claims(self.store) and not expired_research_notes(self.store):
            return
        with self.store.batch():
            for item in expired_market_claims(self.store):
                self.store.retire_market_row(item.id)
            for note in expired_research_notes(self.store):
                self.store.retire_research_row(note.id)

    def reset(self) -> dict[str, Any]:
        """Forget every holding, interest note and research pointer. MarketState stays."""
        count = self.store.forget_user_memory()
        return {"forgotten": count}

    def capture_holdings_from_utterance(self, text: str, model: Complete | None = None) -> list[dict[str, Any]]:
        """Persist the holdings and exits the user volunteers in `text`, one extractor call per message.

        `model` is the chat session's own model call. With neither it nor a `capture_model`, capture is off.
        Only a correction moves a known cost basis, a buy at a new price is an add-on fill, and a fact
        against the held direction writes nothing.
        """
        complete = self.capture_model or model
        if complete is None or not str(text or "").strip():
            return []
        held = [
            (h.symbol, None if h.cost_basis is None else str(h.cost_basis))
            for h in self.store.list_holdings(status="active")
        ]
        # The model call runs outside the lock, so it does not hold up other turns.
        items = extract_holdings(text, held, complete)
        out: list[dict[str, Any]] = []
        # One transaction: two turns capturing at once must not both supersede the same row.
        with self.store.batch():
            active = {h.symbol: h for h in self.store.list_holdings(status="active")}
            for item in items:
                if item.action == "close":
                    if item.symbol in active:
                        out.append(self.close_holding(symbol=item.symbol))
                    continue
                result = self._capture_one(item, active.get(item.symbol))
                if result is not None:
                    out.append(result)
        return out

    def _capture_one(self, item: HoldingUtterance, existing: Holding | None) -> dict[str, Any] | None:
        if existing is not None:
            # A cost statement carries no direction of its own. It follows the row.
            short = _is_short(item.size_hint)
            if item.action == "correct" and item.size_hint is None:
                short = _is_short(existing.size_hint)
            if short != _is_short(existing.size_hint):
                return None
        action = item.action
        has_cost = existing is not None and existing.cost_basis is not None and str(existing.cost_basis).strip() != ""
        # A buy at a new price over a known cost is a fill, not a new cost basis.
        if action == "remember" and has_cost and item.cost_basis is not None:
            if not _same_price(item.cost_basis, existing.cost_basis):  # type: ignore[union-attr]
                action = "add"
        if action == "add":
            return self._capture_add_on(item, existing)
        if existing is None:
            holding = Holding(symbol=item.symbol, cost_basis=item.cost_basis, size_hint=item.size_hint)
        else:
            if action == "correct":
                cost = item.cost_basis if item.cost_basis is not None else existing.cost_basis
            else:
                # Same price or no price: a restatement keeps the recorded cost.
                cost = existing.cost_basis if has_cost else item.cost_basis
            holding = Holding(
                symbol=item.symbol,
                cost_basis=cost,
                size_hint=item.size_hint or existing.size_hint,
                add_ons=list(existing.add_ons),
            )
        saved = self.store.put_holding(holding)
        # An unchanged restatement returns the existing row. It is not a new capture.
        if existing is not None and saved.id == existing.id:
            return None
        return {"holding": saved.to_dict()}

    def _capture_add_on(self, item: HoldingUtterance, existing: Holding | None) -> dict[str, Any] | None:
        today = date.today().isoformat()
        fill = {"price": item.cost_basis, "size_hint": item.size_hint, "as_of": today}
        if existing is None:
            saved = self.store.put_holding(Holding(symbol=item.symbol, size_hint=item.size_hint, add_ons=[fill]))
            return {"holding": saved.to_dict()}
        last = existing.add_ons[-1] if existing.add_ons else None
        if item.cost_basis is None:
            # A priceless repeat on the same day is the same fill.
            if last is not None and last.get("price") is None and last.get("as_of") == today:
                return None
        elif _same_price(item.cost_basis, existing.cost_basis) or (
            last is not None and _same_price(item.cost_basis, last.get("price"))
        ):
            return None
        holding = Holding(
            symbol=item.symbol,
            cost_basis=existing.cost_basis,
            size_hint=existing.size_hint,
            as_of=existing.as_of,
            source=existing.source,
            add_ons=(list(existing.add_ons) + [fill])[-ADD_ON_CAP:],
        )
        saved = self.store.put_holding(holding)
        return {"holding": saved.to_dict(), "added_fill": fill}

    def remember_interest(
        self,
        *,
        symbol: str,
        why: str | None = None,
        as_of: str | None = None,
    ) -> dict[str, Any]:
        """Supersede the symbol's active note. A blank or missing why keeps the active note's why."""
        symbol_u = symbol.strip().upper()
        why = (why or "").strip() or None
        with self.store.batch():
            if why is None:
                active = next(iter(self.store.list_interest_notes(status="active", symbol=symbol_u)), None)
                why = active.why if active is not None else None
            note = InterestNote(symbol=symbol_u, why=why, as_of=as_of_day(as_of))
            saved = self.store.put_interest_note(note)
        return {"interest_note": saved.to_dict()}

    def forget_interest(self, *, symbol: str) -> dict[str, Any]:
        """Forget the symbol's active note: it leaves the overview, interests_snapshot and memory_get."""
        symbol_u = symbol.strip().upper()
        marked = self.store.forget_interest_note(symbol_u)
        return {"symbol": symbol_u, "forgotten": marked > 0}

    def record_research_note(
        self,
        *,
        task_id: str,
        question: str,
        ticker: str | None,
        title: str,
        tickers: list[str],
        report_status: str,
        completed_at: str | None = None,
    ) -> dict[str, Any]:
        """Leave a pointer to a finished research run. It supersedes the same question's last one.

        A run that finished at or before the last reset leaves nothing.
        """
        reset_at = self.store.reset_at()
        if completed_at and reset_at and datetime.fromisoformat(completed_at) <= datetime.fromisoformat(reset_at):
            return {"research_note": None}
        symbols = list(dict.fromkeys(str(symbol).strip().upper() for symbol in tickers if str(symbol or "").strip()))
        note = ResearchNote(
            task_id=task_id,
            question_hash=research_question_hash(question, ticker),
            title=numberless(title)[:RESEARCH_TITLE_CAP].rstrip() or ", ".join(symbols) or "untitled research run",
            tickers=symbols,
            report_status=report_status,
        )
        saved = self.store.put_research_note(note)
        return {"research_note": saved.to_dict()}

    def market_state(self, horizon: str | None = None) -> dict[str, Any]:
        self._retire_expired()
        items = self.store.list_market_state(
            status="active",
            horizon=horizon if horizon in MARKET_HORIZONS else None,  # type: ignore[arg-type]
        )
        # As in the overview: a live-data row that reached the store some other way is never served as memory.
        items = [item for item in items if not is_live_data_key(item.key)]
        return {
            "items": [item.to_dict() for item in items],
            "count": len(items),
            "horizon": horizon,
        }

    def holdings_snapshot(self) -> dict[str, Any]:
        active = self.store.list_holdings(status="active")
        closed = self.store.closed_positions(exclude=[h.symbol for h in active])
        return {
            "holdings": [h.to_dict() for h in active],
            "count": len(active),
            "closed": [h.to_dict() for h in closed],
            "closed_count": len(closed),
        }

    def interests_snapshot(self, *, watchlist_items: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        notes = [n.to_dict() for n in self.store.list_interest_notes(status="active")]
        watchlist = list(watchlist_items or [])
        return {
            "interest_notes": notes,
            "watchlist": watchlist,
            "notes_count": len(notes),
            "watchlist_count": len(watchlist),
        }

    def research_notes(self) -> list[ResearchNote]:
        """Active research pointers, newest first, after retiring the expired ones."""
        self._retire_expired()
        return self.store.list_research_notes(status="active")

    def memory_get(self, symbol: str) -> dict[str, Any]:
        self._retire_expired()
        return self.store.get_symbol_bundle(symbol)


def get_agent_memory_service() -> "AgentMemoryService":
    global _MEMORY_SERVICE
    with _MEMORY_SERVICE_LOCK:
        if _MEMORY_SERVICE is None:
            _MEMORY_SERVICE = AgentMemoryService()
        return _MEMORY_SERVICE


def reset_agent_memory_service_for_tests(service: AgentMemoryService | None = None) -> None:
    global _MEMORY_SERVICE
    with _MEMORY_SERVICE_LOCK:
        _MEMORY_SERVICE = service
