"""SQLite source-of-truth store for agent memory."""

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from threading import RLock
from typing import Any, Iterable

from .contracts import (
    Holding,
    InterestNote,
    MarketHorizon,
    MarketStateItem,
    MemoryCompartment,
    ResearchNote,
    utc_now,
)


class MemoryStore:
    """Append-friendly SQLite memory store (non-TTL)."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = RLock()
        self._batch_connection: sqlite3.Connection | None = None
        self._ensure_schema()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.db_path, timeout=30)
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA synchronous=NORMAL")
        return connection

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            if self._batch_connection is not None:
                yield self._batch_connection
                return
            with self._connect() as connection:
                yield connection

    @contextmanager
    def batch(self) -> Iterator[None]:
        """Run every read and write inside one write-locked transaction. An exception rolls all of it back.

        A batch inside a batch joins the outer one.
        """
        with self._lock:
            if self._batch_connection is not None:
                yield
                return
            connection = self._connect()
            self._batch_connection = connection
            try:
                with connection:
                    connection.execute("BEGIN IMMEDIATE")
                    yield
            finally:
                self._batch_connection = None
                connection.close()

    def _ensure_schema(self) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS agent_memory (
                    id TEXT PRIMARY KEY,
                    compartment TEXT NOT NULL,
                    horizon TEXT,
                    key TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    status TEXT NOT NULL,
                    as_of TEXT NOT NULL,
                    source TEXT,
                    supersedes_id TEXT,
                    updated_at TEXT NOT NULL,
                    mirrored_at TEXT
                )
                """
            )
            connection.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_agent_memory_active
                ON agent_memory(compartment, key, status, as_of)
                """
            )
            connection.execute("CREATE TABLE IF NOT EXISTS agent_memory_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")

    def _upsert_row(
        self,
        *,
        record_id: str,
        compartment: MemoryCompartment,
        key: str,
        payload: dict[str, Any],
        status: str,
        as_of: str,
        source: str | None = None,
        horizon: str | None = None,
        supersedes_id: str | None = None,
        updated_at: str | None = None,
    ) -> None:
        stamp = updated_at or utc_now().isoformat()
        payload = dict(payload)
        payload["id"] = record_id
        payload["updated_at"] = stamp
        with self._connection() as connection:
            connection.execute(
                """
                INSERT INTO agent_memory(
                    id, compartment, horizon, key, payload_json,
                    status, as_of, source, supersedes_id, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    compartment=excluded.compartment,
                    horizon=excluded.horizon,
                    key=excluded.key,
                    payload_json=excluded.payload_json,
                    status=excluded.status,
                    as_of=excluded.as_of,
                    source=excluded.source,
                    supersedes_id=excluded.supersedes_id,
                    updated_at=excluded.updated_at
                """,
                (
                    record_id,
                    compartment,
                    horizon,
                    key,
                    json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
                    status,
                    as_of,
                    source,
                    supersedes_id,
                    stamp,
                ),
            )

    def _mark_status(self, record_id: str, status: str) -> None:
        stamp = utc_now().isoformat()
        with self._connection() as connection:
            row = connection.execute(
                "SELECT payload_json FROM agent_memory WHERE id = ?",
                (record_id,),
            ).fetchone()
            if row is None:
                return
            payload = json.loads(str(row[0]))
            payload["status"] = status
            payload["updated_at"] = stamp
            connection.execute(
                """
                UPDATE agent_memory
                SET status = ?, payload_json = ?, updated_at = ?
                WHERE id = ?
                """,
                (status, json.dumps(payload, ensure_ascii=False, separators=(",", ":")), stamp, record_id),
            )

    def _list(
        self,
        *,
        compartment: MemoryCompartment,
        status: str | None = "active",
        key: str | None = None,
        horizon: MarketHorizon | None = None,
    ) -> list[dict[str, Any]]:
        clauses = ["compartment = ?"]
        params: list[Any] = [compartment]
        if status is not None:
            clauses.append("status = ?")
            params.append(status)
        if key is not None:
            clauses.append("key = ?")
            params.append(key.upper() if compartment != "market" else key)
        if horizon is not None:
            clauses.append("horizon = ?")
            params.append(horizon)
        sql = (
            "SELECT payload_json FROM agent_memory WHERE "
            + " AND ".join(clauses)
            + " ORDER BY as_of DESC, updated_at DESC"
        )
        with self._connection() as connection:
            rows = connection.execute(sql, params).fetchall()
        return [json.loads(str(row[0])) for row in rows]

    # --- MarketState -----------------------------------------------------

    def retire_market_keys_not_in_batch(
        self,
        *,
        source: str,
        keep: set[tuple[str, str]],
    ) -> int:
        """Supersede this source's active rows whose (horizon, key) is not in keep, and any row that replaced one
        of this source's rows, such as a manual fix of a newsletter claim. An empty keep retires nothing."""
        if not keep:
            return 0
        retired = 0
        for existing in self.list_market_state(status="active"):
            if existing.source != source and self._origin_source(existing.supersedes_id) != source:
                continue
            if (existing.horizon, existing.key) in keep:
                continue
            self._mark_status(existing.id, "superseded")
            retired += 1
        return retired

    def _origin_source(self, record_id: str | None) -> str | None:
        """The source of the first non-manual row in a supersedes chain, so a fix of a fix traces to its origin."""
        for _ in range(50):
            if not record_id:
                return None
            with self._connection() as connection:
                row = connection.execute(
                    "SELECT source, supersedes_id FROM agent_memory WHERE id = ?", (record_id,)
                ).fetchone()
            if row is None or row[0] != "manual":
                return None if row is None else row[0]
            record_id = row[1]
        return None

    def retire_market_claim(self, horizon: str, key: str) -> int:
        """Supersede the active row for (horizon, key) with no successor. Returns the rows retired."""
        with self.batch():
            retired = 0
            for existing in self.list_market_state(status="active", horizon=horizon):  # type: ignore[arg-type]
                if existing.key == key:
                    self._mark_status(existing.id, "superseded")
                    retired += 1
            return retired

    def retire_market_row(self, record_id: str) -> None:
        """Supersede one market row by id with no successor. A fresh row under the same key is untouched."""
        self._mark_status(record_id, "superseded")

    def retire_research_row(self, record_id: str) -> None:
        """Supersede one research pointer by id with no successor."""
        self._mark_status(record_id, "superseded")

    def put_market_state(self, item: MarketStateItem, *, supersede_active_same_key: bool = True) -> MarketStateItem:
        with self.batch():
            if supersede_active_same_key:
                for existing in self.list_market_state(status="active", horizon=item.horizon):
                    if existing.key != item.key or existing.id == item.id:
                        continue
                    if (
                        existing.claim == item.claim
                        and existing.as_of == item.as_of
                        and existing.rank == item.rank
                        and existing.evidence == item.evidence
                    ):
                        return existing
                    item.supersedes_id = item.supersedes_id or existing.id
                    self._mark_status(existing.id, "superseded")
            item.updated_at = utc_now().isoformat()
            self._upsert_row(
                record_id=item.id,
                compartment="market",
                key=item.key,
                payload=item.to_dict(),
                status=item.status,
                as_of=item.as_of,
                source=item.source,
                horizon=item.horizon,
                supersedes_id=item.supersedes_id,
                updated_at=item.updated_at,
            )
            return item

    def list_market_state(
        self,
        *,
        status: str | None = "active",
        horizon: MarketHorizon | None = None,
    ) -> list[MarketStateItem]:
        return [
            MarketStateItem.from_dict(row) for row in self._list(compartment="market", status=status, horizon=horizon)
        ]

    # --- Holdings --------------------------------------------------------

    def put_holding(self, holding: Holding, *, supersede_active_same_symbol: bool = True) -> Holding:
        with self.batch():
            symbol = holding.symbol.upper()
            holding.symbol = symbol
            if supersede_active_same_symbol:
                for existing in self.list_holdings(status="active"):
                    if existing.symbol != symbol or existing.id == holding.id:
                        continue
                    same_cost = str(existing.cost_basis or "") == str(holding.cost_basis or "")
                    same_size = str(existing.size_hint or "") == str(holding.size_hint or "")
                    same_add_ons = existing.add_ons == holding.add_ons
                    if same_cost and same_size and same_add_ons and holding.status == "active":
                        return existing
                    holding.supersedes_id = holding.supersedes_id or existing.id
                    self._mark_status(existing.id, "superseded")
            holding.updated_at = utc_now().isoformat()
            self._upsert_row(
                record_id=holding.id,
                compartment="holding",
                key=symbol,
                payload=holding.to_dict(),
                status=holding.status,
                as_of=holding.as_of,
                source=holding.source,
                supersedes_id=holding.supersedes_id,
                updated_at=holding.updated_at,
            )
            return holding

    def list_holdings(self, *, status: str | None = "active", symbol: str | None = None) -> list[Holding]:
        rows = self._list(compartment="holding", status=status, key=symbol.upper() if symbol else None)
        return [Holding.from_dict(row) for row in rows]

    def close_holding(self, symbol: str, *, forget: bool = False) -> tuple[int, int]:
        """Close the active rows. Forget marks every active or closed row `forgotten`.

        Returns (active rows closed, rows marked).
        """
        with self.batch():
            closed = 0
            for existing in self.list_holdings(status="active", symbol=symbol):
                self._mark_status(existing.id, "forgotten" if forget else "closed")
                closed += 1
            marked = closed
            if forget:
                for existing in self.list_holdings(status="closed", symbol=symbol):
                    self._mark_status(existing.id, "forgotten")
                    marked += 1
            return closed, marked

    def closed_positions(self, *, exclude: Iterable[str] = ()) -> list[Holding]:
        """The last closed row per symbol not held now, newest close first. A close stamps `updated_at`."""
        skip = {symbol.upper() for symbol in exclude}
        latest: dict[str, Holding] = {}
        for holding in self.list_holdings(status="closed"):
            if holding.symbol in skip:
                continue
            if holding.symbol not in latest or holding.updated_at > latest[holding.symbol].updated_at:
                latest[holding.symbol] = holding
        return sorted(latest.values(), key=lambda h: h.updated_at, reverse=True)

    # --- Interest notes --------------------------------------------------

    def put_interest_note(self, note: InterestNote, *, supersede_active_same_symbol: bool = True) -> InterestNote:
        with self.batch():
            symbol = note.symbol.upper()
            note.symbol = symbol
            if supersede_active_same_symbol:
                for existing in self.list_interest_notes(status="active"):
                    if existing.symbol == symbol and existing.id != note.id:
                        note.supersedes_id = note.supersedes_id or existing.id
                        self._mark_status(existing.id, "superseded")
            note.updated_at = utc_now().isoformat()
            self._upsert_row(
                record_id=note.id,
                compartment="interest_note",
                key=symbol,
                payload=note.to_dict(),
                status=note.status,
                as_of=note.as_of,
                supersedes_id=note.supersedes_id,
                updated_at=note.updated_at,
            )
            return note

    def forget_interest_note(self, symbol: str) -> int:
        """Mark the symbol's active note `forgotten`. Returns the rows marked."""
        with self.batch():
            marked = 0
            for existing in self.list_interest_notes(status="active", symbol=symbol):
                self._mark_status(existing.id, "forgotten")
                marked += 1
            return marked

    def list_interest_notes(self, *, status: str | None = "active", symbol: str | None = None) -> list[InterestNote]:
        rows = self._list(compartment="interest_note", status=status, key=symbol.upper() if symbol else None)
        return [InterestNote.from_dict(row) for row in rows]

    # --- Research notes ------------------------------------------------

    def put_research_note(self, note: ResearchNote) -> ResearchNote:
        """One active note per question hash. A redelivered task is a no-op."""
        with self.batch():
            for existing in self.list_research_notes(status="active"):
                if existing.question_hash != note.question_hash or existing.id == note.id:
                    continue
                if existing.task_id == note.task_id:
                    return existing
                note.supersedes_id = note.supersedes_id or existing.id
                self._mark_status(existing.id, "superseded")
            note.updated_at = utc_now().isoformat()
            self._upsert_row(
                record_id=note.id,
                compartment="research_note",
                key=note.question_hash,
                payload=note.to_dict(),
                status=note.status,
                as_of=note.as_of,
                supersedes_id=note.supersedes_id,
                updated_at=note.updated_at,
            )
            return note

    def list_research_notes(self, *, status: str | None = "active", symbol: str | None = None) -> list[ResearchNote]:
        notes = [ResearchNote.from_dict(row) for row in self._list(compartment="research_note", status=status)]
        if symbol is None:
            return notes
        return [note for note in notes if symbol.upper() in note.tickers]

    def get_symbol_bundle(self, symbol: str) -> dict[str, Any]:
        symbol_u = symbol.upper()
        holdings = self.list_holdings(status="active", symbol=symbol_u)
        notes = self.list_interest_notes(status="active", symbol=symbol_u)
        closed = [] if holdings else self.closed_positions()
        closed = [h for h in closed if h.symbol == symbol_u]
        return {
            "symbol": symbol_u,
            "holding": holdings[0].to_dict() if holdings else None,
            # A position the user said they sold: not held now, but not "never held" either.
            "closed_holding": closed[0].to_dict() if closed else None,
            "interest_note": notes[0].to_dict() if notes else None,
            "research_notes": [note.to_dict() for note in self.list_research_notes(status="active", symbol=symbol_u)],
        }

    def forget_user_memory(self) -> int:
        """Mark every holding, interest note and research pointer `forgotten`, and stamp the reset time. MarketState stays."""
        with self.batch():
            with self._connection() as connection:
                ids = [
                    str(row[0])
                    for row in connection.execute(
                        "SELECT id FROM agent_memory WHERE compartment != 'market' AND status != 'forgotten'"
                    ).fetchall()
                ]
            for record_id in ids:
                self._mark_status(record_id, "forgotten")
            with self._connection() as connection:
                connection.execute(
                    "INSERT OR REPLACE INTO agent_memory_meta(key, value) VALUES ('reset_at', ?)",
                    (utc_now().isoformat(),),
                )
        return len(ids)

    def reset_at(self) -> str | None:
        """When `forget_user_memory` last ran, as an ISO time, or None if it never ran."""
        with self._connection() as connection:
            row = connection.execute("SELECT value FROM agent_memory_meta WHERE key = 'reset_at'").fetchone()
        return None if row is None else str(row[0])

    def export_unmirrored(self) -> list[dict[str, Any]]:
        """Every row changed since it was last mirrored, whatever its status."""
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT payload_json FROM agent_memory WHERE mirrored_at IS NULL OR mirrored_at != updated_at"
            ).fetchall()
        return [json.loads(str(row[0])) for row in rows]

    def mark_mirrored(self, records: Iterable[dict[str, Any]]) -> None:
        """Stamp each exported row as mirrored. A row changed since export stays pending."""
        with self._connection() as connection:
            connection.executemany(
                "UPDATE agent_memory SET mirrored_at = updated_at WHERE id = ? AND updated_at = ?",
                [(record["id"], record["updated_at"]) for record in records],
            )
