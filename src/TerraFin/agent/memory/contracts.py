"""Contracts for TerraFin agent memory (MarketState + Holdings + Interests + research pointers)."""

import hashlib
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from typing import Any, Iterable, Literal, get_args
from uuid import uuid4


MarketHorizon = Literal["structural", "theme", "tactical"]
# Every horizon, broadest first: the order WorkingMemory prints them in.
MARKET_HORIZONS: tuple[str, ...] = get_args(MarketHorizon)
MemoryCompartment = Literal["market", "holding", "interest_note", "research_note"]
MemoryStatus = Literal["active", "superseded", "closed", "forgotten"]
MarketSource = Literal["newsletter", "manual", "derived"]
HoldingSource = Literal["user_stated", "manual"]

# Climate line: WorkingMemory labels it `regime:`, not a structural narrative.
REGIME_KEY = "regime"

# Names the ranked drivers a snapshot dropped at the horizon cap, labeled `overflow:`, never a driver.
OVERFLOW_KEY = "_cap_overflow"
# The one horizon each sidecar key lives in, so a second writer cannot leave two active.
SIDECAR_HORIZONS = {REGIME_KEY: "structural", OVERFLOW_KEY: "tactical"}

# Add-on fills kept on one holding row. The oldest drops first.
ADD_ON_CAP = 10

# Report statuses whose run leaves a research pointer in memory.
RESEARCH_NOTE_STATUSES = frozenset({"ok", "partial"})

# Longest research-pointer title kept, so two pointers fit the WorkingMemory budget.
RESEARCH_TITLE_CAP = 80

# A number-shaped run: digits with their separators, sign, currency, percent and attached unit.
_NUMBER_RUN = re.compile(r"[-+]?[$€£¥₩]?\d[\d.,]*(?:%|[A-Za-z]+)?")

# Quotes and indicator readings: stale within a session, so fetched live and never kept as MarketState.
_LIVE_DATA_KEYS = frozenset({"fear_greed", "session_tape", "rates_flows"})
_LIVE_DATA_PREFIXES = ("featured_",)


def is_live_data_key(key: str) -> bool:
    """True for live-data keys: quotes and indicator readings that go stale within a session."""
    normalized = str(key or "").strip().lower()
    return normalized in _LIVE_DATA_KEYS or normalized.startswith(_LIVE_DATA_PREFIXES)


def is_horizon_bucket_key(key: str) -> bool:
    """False for climate / overflow sidecars that are not ranked drivers."""
    normalized = str(key or "").strip().lower()
    return normalized not in {REGIME_KEY, OVERFLOW_KEY} and not is_live_data_key(normalized)


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def as_of_day(value: date | datetime | str | None) -> str:
    if value is None:
        return date.today().isoformat()
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    text = str(value).strip()
    return text or date.today().isoformat()


def optional_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def watchlist_symbols(items: Iterable[Any]) -> list[str]:
    """The non-empty `symbol` (or `ticker`) of each watchlist item dict, stripped."""
    symbols = (str(item.get("symbol") or item.get("ticker") or "").strip() for item in items if isinstance(item, dict))
    return [symbol for symbol in symbols if symbol]


def new_memory_id(prefix: str = "mem") -> str:
    return f"{prefix}_{uuid4().hex[:12]}"


def numberless(text: str) -> str:
    """`text` with every number-shaped run removed and whitespace collapsed."""
    return " ".join(_NUMBER_RUN.sub(" ", str(text or "")).split())


def research_question_hash(question: str, ticker: str | None = None) -> str:
    """Identity of a research question: the run's ticker plus its case- and space-folded text."""
    folded = " ".join(str(question or "").lower().split())
    return hashlib.sha256(f"{(ticker or '').strip().upper()}\n{folded}".encode("utf-8")).hexdigest()[:16]


@dataclass(slots=True)
class EvidenceRef:
    ref: str
    quote: str | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"ref": self.ref}
        if self.quote:
            out["quote"] = self.quote
        return out

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "EvidenceRef":
        return cls(ref=str(payload.get("ref") or ""), quote=payload.get("quote"))


@dataclass(slots=True)
class MarketStateItem:
    horizon: MarketHorizon
    key: str
    claim: str
    id: str = field(default_factory=lambda: new_memory_id("mkt"))
    as_of: str = field(default_factory=lambda: date.today().isoformat())
    source: MarketSource = "manual"
    status: MemoryStatus = "active"
    evidence: list[EvidenceRef] = field(default_factory=list)
    supersedes_id: str | None = None
    updated_at: str = field(default_factory=lambda: utc_now().isoformat())
    rank: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "compartment": "market",
            "horizon": self.horizon,
            "key": self.key,
            "claim": self.claim,
            "as_of": self.as_of,
            "source": self.source,
            "status": self.status,
            "evidence": [item.to_dict() for item in self.evidence],
            "supersedes_id": self.supersedes_id,
            "updated_at": self.updated_at,
            "rank": self.rank,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "MarketStateItem":
        evidence_raw = payload.get("evidence") or []
        evidence = [
            EvidenceRef.from_dict(item) if isinstance(item, dict) else EvidenceRef(ref=str(item))
            for item in evidence_raw
        ]
        return cls(
            id=str(payload.get("id") or new_memory_id("mkt")),
            horizon=str(payload.get("horizon") or "theme"),  # type: ignore[arg-type]
            key=str(payload.get("key") or ""),
            claim=str(payload.get("claim") or ""),
            as_of=as_of_day(payload.get("as_of")),
            source=str(payload.get("source") or "manual"),  # type: ignore[arg-type]
            status=str(payload.get("status") or "active"),  # type: ignore[arg-type]
            evidence=evidence,
            supersedes_id=payload.get("supersedes_id"),
            updated_at=str(payload.get("updated_at") or utc_now().isoformat()),
            rank=optional_int(payload.get("rank")),
        )


@dataclass(slots=True)
class Holding:
    symbol: str
    id: str = field(default_factory=lambda: new_memory_id("hld"))
    cost_basis: str | float | int | None = None
    size_hint: str | None = None
    as_of: str = field(default_factory=lambda: date.today().isoformat())
    source: HoldingSource = "user_stated"
    status: MemoryStatus = "active"
    supersedes_id: str | None = None
    updated_at: str = field(default_factory=lambda: utc_now().isoformat())
    # Each fill is {"price", "size_hint", "as_of"}. An add-on never moves cost_basis.
    add_ons: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "compartment": "holding",
            "key": self.symbol.upper(),
            "symbol": self.symbol.upper(),
            "cost_basis": self.cost_basis,
            "size_hint": self.size_hint,
            "as_of": self.as_of,
            "source": self.source,
            "status": self.status,
            "supersedes_id": self.supersedes_id,
            "updated_at": self.updated_at,
            "add_ons": [dict(fill) for fill in self.add_ons],
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "Holding":
        symbol = str(payload.get("symbol") or payload.get("key") or "").upper()
        return cls(
            id=str(payload.get("id") or new_memory_id("hld")),
            symbol=symbol,
            cost_basis=payload.get("cost_basis"),
            size_hint=payload.get("size_hint"),
            as_of=as_of_day(payload.get("as_of")),
            source=str(payload.get("source") or "user_stated"),  # type: ignore[arg-type]
            status=str(payload.get("status") or "active"),  # type: ignore[arg-type]
            supersedes_id=payload.get("supersedes_id"),
            updated_at=str(payload.get("updated_at") or utc_now().isoformat()),
            add_ons=[dict(fill) for fill in payload.get("add_ons") or [] if isinstance(fill, dict)],
        )


@dataclass(slots=True)
class InterestNote:
    symbol: str
    why: str | None = None
    id: str = field(default_factory=lambda: new_memory_id("int"))
    as_of: str = field(default_factory=lambda: date.today().isoformat())
    status: MemoryStatus = "active"
    supersedes_id: str | None = None
    updated_at: str = field(default_factory=lambda: utc_now().isoformat())

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "compartment": "interest_note",
            "key": self.symbol.upper(),
            "symbol": self.symbol.upper(),
            "why": self.why,
            "as_of": self.as_of,
            "status": self.status,
            "supersedes_id": self.supersedes_id,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "InterestNote":
        symbol = str(payload.get("symbol") or payload.get("key") or "").upper()
        return cls(
            id=str(payload.get("id") or new_memory_id("int")),
            symbol=symbol,
            why=payload.get("why"),
            as_of=as_of_day(payload.get("as_of")),
            status=str(payload.get("status") or "active"),  # type: ignore[arg-type]
            supersedes_id=payload.get("supersedes_id"),
            updated_at=str(payload.get("updated_at") or utc_now().isoformat()),
        )


@dataclass(slots=True)
class ResearchNote:
    """Pointer to a finished deep-research run. It holds no claim, value or question text."""

    task_id: str
    question_hash: str
    title: str
    tickers: list[str] = field(default_factory=list)
    report_status: str = "ok"
    id: str = field(default_factory=lambda: new_memory_id("rsn"))
    as_of: str = field(default_factory=lambda: date.today().isoformat())
    status: MemoryStatus = "active"
    supersedes_id: str | None = None
    updated_at: str = field(default_factory=lambda: utc_now().isoformat())

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "compartment": "research_note",
            "key": self.question_hash,
            "task_id": self.task_id,
            "question_hash": self.question_hash,
            "title": self.title,
            "tickers": list(self.tickers),
            "report_status": self.report_status,
            "as_of": self.as_of,
            "status": self.status,
            "supersedes_id": self.supersedes_id,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "ResearchNote":
        return cls(
            id=str(payload.get("id") or new_memory_id("rsn")),
            task_id=str(payload.get("task_id") or ""),
            question_hash=str(payload.get("question_hash") or payload.get("key") or ""),
            title=str(payload.get("title") or ""),
            tickers=[str(symbol).upper() for symbol in payload.get("tickers") or []],
            report_status=str(payload.get("report_status") or "ok"),
            as_of=as_of_day(payload.get("as_of")),
            status=str(payload.get("status") or "active"),  # type: ignore[arg-type]
            supersedes_id=payload.get("supersedes_id"),
            updated_at=str(payload.get("updated_at") or utc_now().isoformat()),
        )


def holding_summary_line(holding: Holding) -> str:
    parts = [holding.symbol]
    if holding.cost_basis is not None and str(holding.cost_basis).strip():
        parts.append(f"~{holding.cost_basis}")
    if holding.size_hint:
        parts.append(str(holding.size_hint))
    line = " ".join(parts) + f" (as of {holding.as_of})"
    # Bounded: one fill shows itself, more show a count and the last fill only.
    if not holding.add_ons:
        return line
    last = holding.add_ons[-1]
    price = f" ~{last['price']}" if last.get("price") is not None else ""
    if len(holding.add_ons) == 1:
        return line + f", added{price} on {last.get('as_of')}"
    return line + f", {len(holding.add_ons)} add-ons, last{price} on {last.get('as_of')}"
