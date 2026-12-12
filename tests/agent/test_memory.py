"""Tests for agent memory store, projector, and the WorkingMemory turn hook."""

import hashlib
import inspect
import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_loop import _fake_chart_opener, _FakeService

from TerraFin.agent.contracts.conversation import TerraFinConversationMessage
from TerraFin.agent.deepresearch.flag import DEEPRESEARCH_ENABLED_ENV
from TerraFin.agent.definitions import DEFAULT_HOSTED_AGENT_NAME
from TerraFin.agent.hosted_runtime import TerraFinHostedAgentRuntime
from TerraFin.agent.loop import TerraFinHostedAgentLoop, TerraFinModelTurn
from TerraFin.agent.memory import (
    MEMORY_ENABLED_ENV,
    MEMORY_TOOL_NAMES,
    AgentMemoryDisabledError,
    AgentMemoryService,
    MemoryStore,
    agent_memory_enabled,
    parse_facts,
    reset_agent_memory_service_for_tests,
    upsert_market_claims,
)
from TerraFin.agent.memory.contracts import MARKET_HORIZONS, Holding, MarketStateItem, ResearchNote, utc_now
from TerraFin.agent.memory.projector import (
    _EXPIRE_AGE_DAYS,
    _HORIZON_CAPS,
    _MAX_AGE_DAYS,
    _RESEARCH_EXPIRE_DAYS,
    DEFAULT_WORKING_MEMORY_CHAR_BUDGET,
    project_working_memory,
)
from TerraFin.agent.runtime import build_default_capability_registry
from TerraFin.agent.runtime.loop import PINNED_CONTEXT_HASH_METADATA_KEY
from TerraFin.agent.runtime.session import focus_ticker
from TerraFin.agent.service.service import TerraFinAgentService


def _enable_memory(monkeypatch) -> None:
    monkeypatch.setenv(MEMORY_ENABLED_ENV, "1")


def _disable_memory(monkeypatch) -> None:
    monkeypatch.setenv(MEMORY_ENABLED_ENV, "0")


def test_memory_store_market_and_holding_supersede(tmp_path: Path) -> None:
    store = MemoryStore(tmp_path / "mem.sqlite3")
    first = store.put_market_state(
        MarketStateItem(horizon="structural", key="ai_narrative", claim="AI is the multi-year equity narrative.")
    )
    second = store.put_market_state(
        MarketStateItem(
            horizon="structural", key="ai_narrative", claim="AI narrative persists but capex scrutiny rises."
        )
    )
    active = store.list_market_state(status="active", horizon="structural")
    assert len(active) == 1
    assert active[0].id == second.id
    assert active[0].supersedes_id == first.id
    assert store.list_market_state(status="superseded")[0].id == first.id

    store.put_holding(Holding(symbol="nvda", cost_basis=180, size_hint="core"))
    store.put_holding(Holding(symbol="NVDA", cost_basis=172, size_hint="core"))
    holdings = store.list_holdings(status="active")
    assert len(holdings) == 1
    assert holdings[0].cost_basis == 172


def test_working_memory_projection_names_no_watchlist_symbol(tmp_path: Path) -> None:
    store = MemoryStore(tmp_path / "mem.sqlite3")
    store.put_market_state(MarketStateItem(horizon="structural", key="ai_narrative", claim="AI remains structural."))
    store.put_market_state(
        MarketStateItem(horizon="theme", key="geopolitics", claim="Geopolitics is an active medium-term theme.")
    )
    store.put_market_state(
        MarketStateItem(horizon="tactical", key="rates_scare", claim="Rate-scare flows dominate the tape.")
    )
    store.put_holding(Holding(symbol="NVDA", cost_basis=180, size_hint="core"))
    text = project_working_memory(store, focus_ticker="NVDA", watchlist_symbols=["NVDA", "TSM"])
    assert "[MARKET — last close, not this session]" in text
    assert "structural (" in text
    assert "[HOLDINGS]" in text
    assert "[INTERESTS]" in text
    assert "NVDA" in text
    assert "[FOCUS — NVDA]" in text
    assert "2 on watchlist" in text
    assert "TSM" not in text


def test_live_data_is_not_injected(tmp_path: Path) -> None:
    store = MemoryStore(tmp_path / "mem.sqlite3")
    store.put_market_state(MarketStateItem(horizon="theme", key="fear_greed", claim="Fear & Greed at Neutral (55)."))
    store.put_market_state(MarketStateItem(horizon="tactical", key="session_tape", claim="SPX -0.02%; NDX -0.08%."))
    store.put_market_state(
        MarketStateItem(horizon="structural", key="regime", claim="Mixed regime with selective risk-taking.")
    )
    text = project_working_memory(store)
    assert "Fear & Greed" not in text
    assert "SPX" not in text
    assert "Mixed regime" in text


class _CaptureModel:
    """Answers "ok" and keeps what each request carried."""

    def __init__(self) -> None:
        self.seen_messages = None
        self.seen_tools = None
        self.seen_options = None

    def complete(self, *, agent, session, conversation, messages, tools, options=None):
        self.seen_messages = messages
        self.seen_tools = tools
        self.seen_options = options
        return TerraFinModelTurn(
            assistant_message=TerraFinConversationMessage(role="assistant", content="ok", blocks=()),
            tool_calls=(),
        )


def _memory_loop(model) -> TerraFinHostedAgentLoop:
    service = _FakeService()
    registry = build_default_capability_registry(service, chart_opener=_fake_chart_opener)
    runtime = TerraFinHostedAgentRuntime(service=service, capability_registry=registry)
    return TerraFinHostedAgentLoop(runtime=runtime, model_client=model)


def test_loop_pins_only_the_fixed_hint_and_offers_the_overview_tool(tmp_path: Path, monkeypatch) -> None:
    from TerraFin.agent.memory.hook import MEMORY_HINT

    _enable_memory(monkeypatch)
    mem = AgentMemoryService(MemoryStore(tmp_path / "mem.sqlite3"), capture_model=_capture_model({}))
    mem.put_market_state(horizon="tactical", key="rates_scare", claim="Rates scare in flows.")
    mem.remember_holding(symbol="NVDA", cost_basis=180, size_hint="core")
    reset_agent_memory_service_for_tests(mem)

    model = _CaptureModel()
    loop = _memory_loop(model)
    session = loop.create_session(agent_name=DEFAULT_HOSTED_AGENT_NAME)
    result = loop.submit_user_message(session.session_id, "how is my book?")

    assert model.seen_options.pinned_context == MEMORY_HINT
    assert "Rates scare" not in MEMORY_HINT and "NVDA" not in MEMORY_HINT
    assert "working_memory" in {getattr(tool, "name", None) for tool in model.seen_tools}
    assert all(MEMORY_HINT not in message.content for message in loop.get_conversation(session.session_id).messages)
    assert (
        result.final_message.metadata[PINNED_CONTEXT_HASH_METADATA_KEY]
        == hashlib.sha256(MEMORY_HINT.encode("utf-8")).hexdigest()[:16]
    )
    # A memory write does not change the pinned text, so the prompt prefix stays cacheable.
    mem.remember_holding(symbol="AAPL", cost_basis=150)
    loop.submit_user_message(session.session_id, "and now?")
    assert model.seen_options.pinned_context == MEMORY_HINT


def test_service_memory_apis(tmp_path: Path, monkeypatch) -> None:
    _enable_memory(monkeypatch)
    mem = AgentMemoryService(MemoryStore(tmp_path / "mem.sqlite3"))
    reset_agent_memory_service_for_tests(mem)
    service = TerraFinAgentService()
    written = service.put_market_state(
        horizon="theme",
        key="geopolitics",
        claim="Geopolitical risk is a medium-term theme.",
        source="manual",
    )
    assert written["item"]["key"] == "geopolitics"
    held = service.remember_holding(symbol="aapl", cost_basis="190", size_hint="satellite")
    assert held["holding"]["symbol"] == "AAPL"
    holdings = service.holdings_snapshot()
    assert holdings["count"] == 1
    interests = service.interests_snapshot()
    assert "watchlist" in interests
    got = service.memory_get("AAPL")
    assert got["holding"]["symbol"] == "AAPL"


def test_newsletter_batch_replaces_that_source_set(tmp_path: Path, monkeypatch) -> None:
    _enable_memory(monkeypatch)
    mem = AgentMemoryService(MemoryStore(tmp_path / "mem.sqlite3"))
    reset_agent_memory_service_for_tests(mem)
    mem.put_market_state(horizon="theme", key="geopolitics", claim="Geopolitics theme.", source="manual")
    upsert_market_claims(
        [
            {"horizon": "theme", "key": "sector_saas", "claim": "SaaS is leading."},
            {"horizon": "theme", "key": "tech_ai", "claim": "AI flow is active."},
        ],
        source="newsletter",
    )
    upsert_market_claims(
        [{"horizon": "theme", "key": "sector_saas", "claim": "SaaS still leads."}],
        source="newsletter",
    )
    active = mem.store.list_market_state(status="active", horizon="theme")
    keys = {item.key: item.source for item in active}
    assert keys.get("sector_saas") == "newsletter"
    assert "tech_ai" not in keys
    assert keys.get("geopolitics") == "manual"


_SITE = "https://nextickdaily.com"
_ISSUES = [
    {"et_date": "2026-11-10", "focus_blocks": [{"key": "TECH_AI_FLOW"}, {"key": "OIL_SHOCK"}, {"key": ""}]},
    {"et_date": "2026-11-09", "focus_blocks": [{"key": "TECH_AI_FLOW"}]},
    {"et_date": "2026-06-10"},
]
_HEADER = '<span style="font-size:16px;font-weight:700;">{}</span>'
_TITLE = '<p style="margin:0 0 4px;font-weight:700;">{}</p>'
_BULLET = '<p style="padding-left:14px;text-indent:-14px;"><span style="font-weight:700;">•&nbsp;</span>{}</p>'
_PAGE = "".join([
    _HEADER.format("Market"), _TITLE.format("Not a focus block"),
    _HEADER.format("Today&#39;s Focus"),
    _TITLE.format("Chips lead again 📈"), "<p>SOXX rose 2.1%</p>", _BULLET.format("Nvidia led"),
    _TITLE.format("Oil sheds its Iran risk ⛽"), "<p>Oil fell 5.8%</p>",
    _TITLE.format("Banks rally"), _TITLE.format("Alphabet jumps 7.3%"),
    _HEADER.format("Next Week"), _TITLE.format("Not a focus block either"),
])


def _serve_site(monkeypatch, pages: dict[str, str]) -> list[str]:
    import io

    from TerraFin.agent.memory import newsletter_feed

    opened: list[str] = []

    def urlopen(request, timeout):
        assert request.get_header("User-agent") == "TerraFin"  # the site refuses Python's default agent
        opened.append(request.full_url)
        return io.BytesIO(pages[request.full_url].encode())

    monkeypatch.setattr(newsletter_feed.urllib.request, "urlopen", urlopen)
    monkeypatch.delenv(newsletter_feed.SITE_URL_ENV, raising=False)
    return opened


def test_newsletter_stores_the_newest_focus_blocks_and_skips_an_issue_already_stored(
    tmp_path: Path, monkeypatch
) -> None:
    from TerraFin.agent.memory import newsletter_feed

    _enable_memory(monkeypatch)
    mem = AgentMemoryService(MemoryStore(tmp_path / "mem.sqlite3"))
    reset_agent_memory_service_for_tests(mem)
    page = f"{_SITE}/en/2026-11-10/"
    opened = _serve_site(monkeypatch, {f"{_SITE}/manifest.json": json.dumps(_ISSUES), page: _PAGE})
    assert newsletter_feed.refresh_newsletter_claims() == 3
    assert opened == [f"{_SITE}/manifest.json", page]
    # Every block is that day's headline, keyed by its title, whatever keys the manifest plans. A title with a
    # number is the day's print and is skipped.
    stored = sorted((i.rank, i.horizon, i.key, i.claim, i.as_of) for i in mem.store.list_market_state())
    assert stored == [
        (1, "tactical", "chips_lead_again", "Chips lead again", "2026-11-10"),
        (2, "tactical", "oil_sheds_its_iran_risk", "Oil sheds its Iran risk", "2026-11-10"),
        (3, "tactical", "banks_rally", "Banks rally", "2026-11-10"),
    ]

    # The same issue again fetches only the manifest, and a retired claim stays retired.
    mem.retire_market_claim(horizon="tactical", key="oil_sheds_its_iran_risk")
    opened.clear()
    assert newsletter_feed.refresh_newsletter_claims() is None
    assert opened == [f"{_SITE}/manifest.json"]
    assert {i.key for i in mem.store.list_market_state()} == {"chips_lead_again", "banks_rally"}


def test_newsletter_off_fetches_nothing_and_a_page_with_no_focus_raises(tmp_path: Path, monkeypatch) -> None:
    from TerraFin.agent.memory import newsletter_feed

    reset_agent_memory_service_for_tests(AgentMemoryService(MemoryStore(tmp_path / "mem.sqlite3")))
    issues = [{"et_date": "2026-11-10", "focus_blocks": [{"key": "OIL_SHOCK"}]}]
    page = f"{_SITE}/en/2026-11-10/"
    opened = _serve_site(monkeypatch, {f"{_SITE}/manifest.json": json.dumps(issues), page: _HEADER.format("Market")})
    assert newsletter_feed.refresh_newsletter_claims() is None and opened == []  # memory off
    _enable_memory(monkeypatch)
    monkeypatch.setenv(newsletter_feed.SITE_URL_ENV, "off")
    assert newsletter_feed.refresh_newsletter_claims() is None and opened == []
    monkeypatch.delenv(newsletter_feed.SITE_URL_ENV)
    with pytest.raises(ValueError, match="has no Today's Focus block"):
        newsletter_feed.refresh_newsletter_claims()


def test_newsletter_horizon_move_drops_old_row(tmp_path: Path, monkeypatch) -> None:
    _enable_memory(monkeypatch)
    mem = AgentMemoryService(MemoryStore(tmp_path / "mem.sqlite3"))
    reset_agent_memory_service_for_tests(mem)
    upsert_market_claims(
        [{"horizon": "theme", "key": "breadth_up", "claim": "Breadth is a theme."}],
        source="newsletter",
    )
    upsert_market_claims(
        [{"horizon": "tactical", "key": "breadth_up", "claim": "Breadth is session-scale."}],
        source="newsletter",
    )
    active = mem.store.list_market_state(status="active")
    assert [(item.horizon, item.key) for item in active] == [("tactical", "breadth_up")]


def test_empty_newsletter_batch_does_not_wipe(tmp_path: Path, monkeypatch) -> None:
    _enable_memory(monkeypatch)
    mem = AgentMemoryService(MemoryStore(tmp_path / "mem.sqlite3"))
    reset_agent_memory_service_for_tests(mem)
    upsert_market_claims(
        [{"horizon": "theme", "key": "sector_saas", "claim": "SaaS is leading."}],
        source="newsletter",
    )
    upsert_market_claims([], source="newsletter")
    active = mem.store.list_market_state(status="active", horizon="theme")
    assert [item.key for item in active] == ["sector_saas"]


def test_manual_fix_of_a_newsletter_claim_keeps_its_rank_and_retires_with_it(tmp_path: Path, monkeypatch) -> None:
    _enable_memory(monkeypatch)
    mem = AgentMemoryService(MemoryStore(tmp_path / "mem.sqlite3"))
    reset_agent_memory_service_for_tests(mem)
    upsert_market_claims(
        [
            {"horizon": "theme", "key": "sector_saas", "claim": "SaaS is leading.", "rank": 1},
            {"horizon": "theme", "key": "tech_ai", "claim": "AI flow is active.", "rank": 2},
        ],
        source="newsletter",
    )
    fix = mem.put_market_state(horizon="theme", key="sector_saas", claim="SaaS is lagging.", source="manual")
    assert fix["item"]["rank"] == 1
    # A fix of the fix still traces back to the newsletter row.
    mem.put_market_state(horizon="theme", key="sector_saas", claim="SaaS is lagging badly.", source="manual")
    upsert_market_claims([{"horizon": "theme", "key": "tech_ai", "claim": "AI flow holds.", "rank": 1}], source="newsletter")
    assert [item.key for item in mem.store.list_market_state(status="active", horizon="theme")] == ["tech_ai"]


def test_sidecar_keys_live_in_one_horizon(tmp_path: Path) -> None:
    mem = AgentMemoryService(MemoryStore(tmp_path / "mem.sqlite3"))
    with pytest.raises(ValueError, match="lives in horizon 'structural'"):
        mem.put_market_state(horizon="tactical", key="regime", claim="Risk-on.", source="manual")
    with pytest.raises(ValueError, match="lives in horizon 'tactical'"):
        mem.put_market_state(horizon="theme", key="_cap_overflow", claim="Not stored: x.", source="manual")


def test_identical_claim_does_not_churn_id(tmp_path: Path) -> None:
    store = MemoryStore(tmp_path / "mem.sqlite3")
    first = store.put_market_state(
        MarketStateItem(horizon="theme", key="geopolitics", claim="Geopolitics is active.", as_of="2026-08-19")
    )
    second = store.put_market_state(
        MarketStateItem(horizon="theme", key="geopolitics", claim="Geopolitics is active.", as_of="2026-08-19")
    )
    assert second.id == first.id
    assert store.list_market_state(status="superseded") == []


def test_regime_is_labeled_climate_and_market_as_of_ignores_holdings(tmp_path: Path) -> None:
    store = MemoryStore(tmp_path / "mem.sqlite3")
    store.put_market_state(
        MarketStateItem(
            horizon="structural",
            key="regime",
            claim="Mixed regime with selective risk-taking.",
            as_of="2026-08-19",
        )
    )
    store.put_market_state(
        MarketStateItem(horizon="structural", key="ai_narrative", claim="AI remains structural.", as_of="2026-08-19")
    )
    store.put_holding(Holding(symbol="NVDA", cost_basis=180, size_hint="core", as_of="2026-09-05"))
    text = project_working_memory(store)
    assert "regime (2026-08-19): Mixed regime" in text
    assert "structural (2026-08-19): AI remains structural." in text
    assert "[MARKET — last close, not this session]" in text
    assert "structural: Mixed regime" not in text
    market = text.split("[MARKET — last close, not this session]\n", 1)[1].split("\n\n", 1)[0]
    assert "2026-09-05" not in market


def test_climate_without_structural_claim_leaves_a_hole(tmp_path: Path) -> None:
    store = MemoryStore(tmp_path / "mem.sqlite3")
    store.put_market_state(
        MarketStateItem(
            horizon="structural",
            key="regime",
            claim="Mixed regime with selective risk-taking.",
            as_of="2026-08-19",
        )
    )
    text = project_working_memory(store)
    assert "regime (2026-08-19): Mixed regime" in text
    assert "none — regime above is climate" in text
    assert "structural (2026-08-19): Mixed" not in text


def test_overflow_sidecar_is_labeled_not_counted_as_tactical(tmp_path: Path) -> None:
    store = MemoryStore(tmp_path / "mem.sqlite3")
    store.put_market_state(
        MarketStateItem(horizon="tactical", key="session_macro_event", claim="FOMC is today.", as_of="2026-08-19")
    )
    store.put_market_state(
        MarketStateItem(
            horizon="tactical",
            key="_cap_overflow",
            claim="Dropped at cap (not stored): tactical:oil_wti",
            as_of="2026-08-19",
        )
    )
    text = project_working_memory(store)
    assert "overflow (2026-08-19): Dropped at cap" in text
    assert "tactical (2026-08-19): FOMC is today." in text
    assert "tactical (2026-08-19): Dropped" not in text


def test_identical_holding_does_not_churn_id(tmp_path: Path) -> None:
    store = MemoryStore(tmp_path / "mem.sqlite3")
    first = store.put_holding(Holding(symbol="NVDA", cost_basis=180, size_hint="core"))
    second = store.put_holding(Holding(symbol="NVDA", cost_basis=180, size_hint="core"))
    assert second.id == first.id
    assert store.list_holdings(status="superseded") == []


def _capture_model(replies: dict[str, list[dict]]):
    """A stand-in capture model: the facts given for the message the prompt ends with."""

    def complete(prompt: str) -> str:
        message = prompt.rsplit("Message: ", 1)[1]
        return json.dumps({"facts": replies.get(message, [])})

    return complete


def _fact(symbol: str, action: str, cost: str | None = None, size: str | None = None) -> dict:
    return {"symbol": symbol, "action": action, "cost_basis": cost, "size_hint": size}


def test_capture_persists_what_the_model_reads(tmp_path: Path) -> None:
    model = _capture_model(
        {
            "나 며칠전에 엔비디아 180달러에 매수!": [_fact("NVDA", "remember", "180", "core")],
            "I sold NVDA": [_fact("NVDA", "close")],
        }
    )
    mem = AgentMemoryService(MemoryStore(tmp_path / "mem.sqlite3"), capture_model=model)
    assert mem.capture_holdings_from_utterance("나 며칠전에 엔비디아 180달러에 매수!")
    held = mem.store.list_holdings(status="active")[0]
    assert (held.symbol, str(held.cost_basis), held.size_hint) == ("NVDA", "180", "core")
    mem.capture_holdings_from_utterance("I sold NVDA")
    assert mem.store.list_holdings(status="active") == []


def test_capture_close_of_an_unheld_name_reports_nothing(tmp_path: Path) -> None:
    mem = AgentMemoryService(
        MemoryStore(tmp_path / "mem.sqlite3"), capture_model=_capture_model({"I sold NVDA": [_fact("NVDA", "close")]})
    )
    assert mem.capture_holdings_from_utterance("I sold NVDA") == []


def test_capture_drops_invalid_model_facts() -> None:
    reply = json.dumps(
        {
            "facts": [
                _fact("엔비디아", "remember", "180"),
                _fact("NVDA", "buy", "180"),
                _fact("$aapl", "remember", "$1,190.5", "100 shares"),
                _fact("MSFT", "correct", "about 400", "huge"),
            ]
        }
    )
    got = [(u.symbol, u.action, u.cost_basis, u.size_hint) for u in parse_facts("Sure: " + reply)]
    assert got == [("AAPL", "remember", "1190.5", "100 shares"), ("MSFT", "correct", None, None)]
    assert parse_facts("no json here") == []


def test_capture_skips_a_paste_past_its_cap() -> None:
    from TerraFin.agent.memory import extractor

    calls = []

    def complete(prompt: str) -> str:
        calls.append(prompt)
        return json.dumps({"facts": [_fact("NVDA", "remember", "180")]})

    text = "I bought NVDA at 180. " + "x" * extractor._MAX_MESSAGE_CHARS
    assert extractor.extract_holdings(text[: extractor._MAX_MESSAGE_CHARS], [], complete)
    assert extractor.extract_holdings(text[: extractor._MAX_MESSAGE_CHARS + 1], [], complete) == []
    assert len(calls) == 1


def test_capture_call_past_its_timeout_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    import threading

    from TerraFin.agent.memory import extractor

    release = threading.Event()

    class _Hung:
        def complete(self, **kwargs):
            release.wait(5)
            raise AssertionError("a late reply is dropped")

    monkeypatch.setattr(extractor, "_TIMEOUT_SECONDS", 0.05)
    try:
        with pytest.raises(TimeoutError):
            extractor.session_complete(_Hung())("prompt")
    finally:
        release.set()


def test_cost_correction_keeps_size_hint(tmp_path: Path) -> None:
    model = _capture_model(
        {
            "I bought NVDA at 172": [_fact("NVDA", "remember", "172")],
            "My cost is actually 172": [_fact("NVDA", "correct", "172")],
        }
    )
    mem = AgentMemoryService(MemoryStore(tmp_path / "mem.sqlite3"), capture_model=model)
    mem.remember_holding(symbol="NVDA", cost_basis=180, size_hint="core", mirror=False)

    # A plain buy at a new price is an add-on fill; the cost basis stays.
    written = mem.capture_holdings_from_utterance("I bought NVDA at 172")
    assert written and written[0]["added_fill"]["price"] == "172"
    held = mem.store.list_holdings(status="active")[0]
    assert (str(held.cost_basis), held.size_hint, [f["price"] for f in held.add_ons]) == ("180", "core", ["172"])
    assert mem.capture_holdings_from_utterance("I bought NVDA at 172") == []
    assert len(mem.store.list_holdings(status="active")[0].add_ons) == 1

    # A correction sets the cost and keeps the size.
    assert mem.capture_holdings_from_utterance("My cost is actually 172")
    held = mem.store.list_holdings(status="active")[0]
    assert (str(held.cost_basis), held.size_hint) == ("172", "core")

    # The model's explicit set keeps the field it did not pass, and clears the cost only when told to.
    mem.remember_holding(symbol="NVDA", cost_basis=175, mirror=False)
    held = mem.store.list_holdings(status="active")[0]
    assert (str(held.cost_basis), held.size_hint) == ("175", "core")
    mem.remember_holding(symbol="NVDA", size_hint="small", mirror=False)
    held = mem.store.list_holdings(status="active")[0]
    assert (str(held.cost_basis), held.size_hint) == ("175", "small")
    mem.remember_holding(symbol="NVDA", clear_cost=True, mirror=False)
    held = mem.store.list_holdings(status="active")[0]
    assert (held.cost_basis, held.size_hint) == (None, "small")


def test_capture_against_the_held_direction_writes_nothing(tmp_path: Path) -> None:
    model = _capture_model(
        {
            "I shorted NVDA at 170": [_fact("NVDA", "remember", "170", "short")],
            "I bought TSLA at 200": [_fact("TSLA", "remember", "200")],
        }
    )
    mem = AgentMemoryService(MemoryStore(tmp_path / "mem.sqlite3"), capture_model=model)
    mem.remember_holding(symbol="NVDA", cost_basis=180, size_hint="core", mirror=False)
    mem.remember_holding(symbol="TSLA", cost_basis=250, size_hint="short", mirror=False)
    before = [h.to_dict() for h in mem.store.list_holdings(status=None)]

    assert mem.capture_holdings_from_utterance("I shorted NVDA at 170") == []
    assert mem.capture_holdings_from_utterance("I bought TSLA at 200") == []
    assert [h.to_dict() for h in mem.store.list_holdings(status=None)] == before


def test_capture_model_sees_the_held_names(tmp_path: Path) -> None:
    prompts: list[str] = []

    def model(prompt: str) -> str:
        prompts.append(prompt)
        return json.dumps({"facts": [_fact("NVDA", "correct", "140")]})

    mem = AgentMemoryService(MemoryStore(tmp_path / "mem.sqlite3"), capture_model=model)
    mem.remember_holding(symbol="NVDA", cost_basis=180, mirror=False)
    assert mem.capture_holdings_from_utterance("My cost basis is 140")
    assert "Held now: NVDA (cost 180)" in prompts[0]
    assert str(mem.store.list_holdings(status="active")[0].cost_basis) == "140"


def test_same_price_restatement_writes_nothing(tmp_path: Path) -> None:
    model = _capture_model({"I bought NVDA at 180": [_fact("NVDA", "remember", "180")]})
    mem = AgentMemoryService(MemoryStore(tmp_path / "mem.sqlite3"), capture_model=model)
    first = mem.remember_holding(symbol="NVDA", cost_basis="180.17", size_hint="core", mirror=False)
    assert mem.capture_holdings_from_utterance("I bought NVDA at 180") == []
    held = mem.store.list_holdings(status="active")
    assert [h.id for h in held] == [first["holding"]["id"]]
    assert held[0].add_ons == []


def test_add_ons_keep_the_newest_ten(tmp_path: Path) -> None:
    replies = {f"I bought more NVDA at {price}": [_fact("NVDA", "add", str(price))] for price in range(101, 113)}
    mem = AgentMemoryService(MemoryStore(tmp_path / "mem.sqlite3"), capture_model=_capture_model(replies))
    mem.remember_holding(symbol="NVDA", cost_basis=180, size_hint="core", mirror=False)
    for price in range(101, 113):
        assert mem.capture_holdings_from_utterance(f"I bought more NVDA at {price}")
    held = mem.store.list_holdings(status="active")[0]
    assert [fill["price"] for fill in held.add_ons] == [str(price) for price in range(103, 113)]
    assert str(held.cost_basis) == "180"


def test_remember_holding_add_on_records_a_fill_and_keeps_the_first_cost(tmp_path: Path) -> None:
    mem = AgentMemoryService(MemoryStore(tmp_path / "mem.sqlite3"))
    with pytest.raises(ValueError, match="not held"):
        mem.remember_holding(symbol="NVDA", cost_basis="172", add_on=True, mirror=False)
    mem.remember_holding(symbol="NVDA", cost_basis="130", size_hint="40 shares", mirror=False)

    added = mem.remember_holding(symbol="nvda", cost_basis="$172", size_hint="10 shares", add_on=True, mirror=False)
    assert added["added_fill"]["price"] == "172"
    assert added["holding"]["cost_basis"] == "130" and added["holding"]["size_hint"] == "40 shares"
    # The same fill again writes nothing.
    assert mem.remember_holding(symbol="NVDA", cost_basis="172", add_on=True, mirror=False)["added_fill"] is None
    with pytest.raises(ValueError, match="do not combine"):
        mem.remember_holding(symbol="NVDA", cost_basis="180", add_on=True, clear_cost=True, mirror=False)
    held = mem.store.list_holdings(status="active", symbol="NVDA")
    assert [fill["price"] for fill in held[0].add_ons] == ["172"]


def test_holding_row_without_add_ons_loads_with_no_fills(tmp_path: Path) -> None:
    store = MemoryStore(tmp_path / "mem.sqlite3")
    payload = {
        "id": "hld_old000000000",
        "compartment": "holding",
        "key": "NVDA",
        "symbol": "NVDA",
        "cost_basis": "180",
        "size_hint": "core",
        "as_of": "2026-09-05",
        "source": "user_stated",
        "status": "active",
        "supersedes_id": None,
        "updated_at": "2026-09-05T00:00:00+00:00",
    }
    with sqlite3.connect(store.db_path) as connection:
        connection.execute(
            "INSERT INTO agent_memory(id, compartment, horizon, key, payload_json, status, as_of, source,"
            " supersedes_id, updated_at) VALUES (?, 'holding', NULL, 'NVDA', ?, 'active', '2026-09-05',"
            " 'user_stated', NULL, '2026-09-05T00:00:00+00:00')",
            (payload["id"], json.dumps(payload)),
        )
    held = store.list_holdings(status="active")[0]
    assert held.add_ons == []
    assert str(held.cost_basis) == "180"


def test_ranked_tactical_drivers_project_in_producer_order(tmp_path: Path) -> None:
    store = MemoryStore(tmp_path / "mem.sqlite3")
    store.put_market_state(
        MarketStateItem(horizon="tactical", key="rates_up", claim="국채 금리 상승.", as_of="2026-09-04", rank=3)
    )
    store.put_market_state(
        MarketStateItem(
            horizon="tactical", key="breadth_up", claim="지수 구성종목 광범위 상승.", as_of="2026-09-04", rank=2
        )
    )
    store.put_market_state(
        MarketStateItem(
            horizon="tactical", key="session_macro_event", claim="FOMC 금리 결정.", as_of="2026-09-04", rank=1
        )
    )
    text = project_working_memory(store)
    fomc = text.index("tactical (2026-09-04): FOMC")
    breadth = text.index("tactical (2026-09-04): 지수")
    rates = text.index("tactical (2026-09-04): 국채")
    assert fomc < breadth < rates


def test_unranked_claims_of_one_day_keep_the_newest_written(tmp_path: Path) -> None:
    store = MemoryStore(tmp_path / "mem.sqlite3")
    for index in range(_HORIZON_CAPS["theme"] + 2):
        store.put_market_state(
            MarketStateItem(horizon="theme", key=f"theme_{index}", claim=f"claim written {index}", as_of="2026-12-06")
        )
    text = project_working_memory(store)
    assert "claim written 0" not in text and "claim written 1" not in text
    assert all(f"claim written {index}" in text for index in (2, 3, 4))


def test_blank_cost_keeps_the_recorded_cost(tmp_path: Path) -> None:
    mem = AgentMemoryService(MemoryStore(tmp_path / "mem.sqlite3"))
    mem.remember_holding(symbol="NVDA", cost_basis="120", mirror=False)
    mem.remember_holding(symbol="NVDA", cost_basis="", size_hint="core", mirror=False)
    held = mem.store.list_holdings(status="active")[0]
    assert (str(held.cost_basis), held.size_hint) == ("120", "core")


def test_close_of_an_unrecorded_symbol_reports_not_closed(tmp_path: Path) -> None:
    mem = AgentMemoryService(MemoryStore(tmp_path / "mem.sqlite3"))
    assert mem.close_holding(symbol="ZZZZ", mirror=False)["closed"] is False
    mem.remember_holding(symbol="NVDA", cost_basis="120", mirror=False)
    assert mem.close_holding(symbol="NVDA", mirror=False)["closed"] is True


def test_hard_trim_cuts_the_overview_to_its_budget(tmp_path: Path) -> None:
    store = MemoryStore(tmp_path / "mem.sqlite3")
    store.put_market_state(MarketStateItem(horizon="theme", key="long_theme", claim="x" * 2500))
    store.put_holding(Holding(symbol="NVDA", cost_basis=180, size_hint="core"))
    text = project_working_memory(store)
    assert "[WorkingMemory truncated]" in text and "NVDA" not in text
    assert len(text) <= DEFAULT_WORKING_MEMORY_CHAR_BUDGET + 8


def test_focus_is_the_latest_ticker_call_not_a_later_guru_or_indicator(tmp_path: Path, monkeypatch) -> None:
    _enable_memory(monkeypatch)
    mem = AgentMemoryService(MemoryStore(tmp_path / "mem.sqlite3"), capture_model=_capture_model({}))
    mem.remember_holding(symbol="NVDA", cost_basis=180, size_hint="core")
    reset_agent_memory_service_for_tests(mem)

    model = _CaptureModel()
    loop = _memory_loop(model)
    session_id = loop.create_session(agent_name=DEFAULT_HOSTED_AGENT_NAME).session_id
    session = loop.runtime.get_session(session_id).session
    calls = [
        ("market_data", {"ticker": "AAPL"}, ("AAPL",)),
        ("market_data", {"ticker": "NVDA"}, ("NVDA",)),
        ("market_data", {"ticker": "AAPL"}, ("AAPL",)),
        ("market_data", {"ticker": "NVDA"}, ("NVDA",)),
        ("portfolio", {"guru": "Warren Buffett"}, ("Warren Buffett",)),
        ("economic", {"indicators": "UNRATE"}, ("UNRATE",)),
    ]
    for name, inputs, focus in calls:
        session.record_focus(*focus)
        session.record_capability_call(name, inputs=inputs, payload={}, focus_items=focus)
    assert session.focus_items[-1] == "UNRATE"
    assert focus_ticker(session.capability_calls) == "NVDA"


def test_loop_pins_a_holding_captured_this_turn(tmp_path: Path, monkeypatch) -> None:
    _enable_memory(monkeypatch)
    capture = _capture_model({"I bought NVDA at 180 as core.": [_fact("NVDA", "remember", "180", "core")]})
    mem = AgentMemoryService(MemoryStore(tmp_path / "mem.sqlite3"), capture_model=capture)
    reset_agent_memory_service_for_tests(mem)

    model = _CaptureModel()
    loop = _memory_loop(model)
    session = loop.create_session(agent_name=DEFAULT_HOSTED_AGENT_NAME)
    loop.submit_user_message(session.session_id, "I bought NVDA at 180 as core.")

    from TerraFin.agent.memory.hook import MEMORY_HINT

    pinned = model.seen_options.pinned_context
    assert pinned.startswith(MEMORY_HINT)
    captured = pinned[pinned.index("[CAPTURED THIS TURN]") :]
    assert "recorded: NVDA" in captured and "180" in captured
    assert mem.store.list_holdings(status="active")[0].symbol == "NVDA"
    # The capture lines are for that turn only.
    loop.submit_user_message(session.session_id, "thanks")
    assert model.seen_options.pinned_context == MEMORY_HINT


def test_memory_defaults_off(monkeypatch) -> None:
    monkeypatch.delenv(MEMORY_ENABLED_ENV, raising=False)
    assert agent_memory_enabled() is False


def test_loop_skips_memory_when_disabled(tmp_path: Path, monkeypatch) -> None:
    _disable_memory(monkeypatch)
    mem = AgentMemoryService(
        MemoryStore(tmp_path / "mem.sqlite3"),
        capture_model=_capture_model(
            {"I bought NVDA at 180 as core. How is my book?": [_fact("NVDA", "remember", "180", "core")]}
        ),
    )
    mem.put_market_state(horizon="tactical", key="rates_scare", claim="Rates scare in flows.")
    reset_agent_memory_service_for_tests(mem)

    model = _CaptureModel()
    loop = _memory_loop(model)
    session = loop.create_session(agent_name=DEFAULT_HOSTED_AGENT_NAME)
    result = loop.submit_user_message(session.session_id, "I bought NVDA at 180 as core. How is my book?")

    assert model.seen_options is None
    assert PINNED_CONTEXT_HASH_METADATA_KEY not in result.final_message.metadata
    blob = "\n".join(str(getattr(m, "content", "")) for m in (model.seen_messages or []))
    assert "WorkingMemory" not in blob
    assert "[HOLDINGS]" not in blob
    assert mem.store.list_holdings(status="active") == []
    tool_names = {getattr(t, "name", None) for t in (model.seen_tools or [])}
    assert tool_names.isdisjoint(MEMORY_TOOL_NAMES)


def test_upsert_noops_when_disabled(tmp_path: Path, monkeypatch) -> None:
    _disable_memory(monkeypatch)
    mem = AgentMemoryService(MemoryStore(tmp_path / "mem.sqlite3"))
    reset_agent_memory_service_for_tests(mem)
    written = upsert_market_claims(
        [{"horizon": "theme", "key": "sector_saas", "claim": "SaaS is leading."}],
        source="newsletter",
    )
    assert written == []
    assert mem.store.list_market_state(status="active") == []


def test_service_memory_apis_reject_when_disabled(monkeypatch) -> None:
    _disable_memory(monkeypatch)
    with pytest.raises(AgentMemoryDisabledError):
        TerraFinAgentService().holdings_snapshot()


def test_working_memory_route_is_503_when_off_and_the_projection_when_on(tmp_path: Path, monkeypatch) -> None:
    from fastapi.testclient import TestClient

    from TerraFin.interface.server import create_app

    class _Watchlist:
        def get_watchlist_snapshot(self):
            return [{"symbol": "NVDA"}, {"symbol": "TSM"}]

    client = TestClient(create_app())
    monkeypatch.setattr("TerraFin.agent.service.service.get_watchlist_service", lambda: _Watchlist())

    _disable_memory(monkeypatch)
    off = client.get("/agent/api/working-memory")
    assert off.status_code == 503
    assert off.json()["error"]["code"] == "agent_memory_disabled"

    _enable_memory(monkeypatch)
    mem = AgentMemoryService(MemoryStore(tmp_path / "mem.sqlite3"))
    mem.put_market_state(horizon="tactical", key="rates_scare", claim="Rates scare in flows.", mirror=False)
    mem.remember_holding(symbol="NVDA", cost_basis=180, mirror=False)
    reset_agent_memory_service_for_tests(mem)
    on = client.get("/agent/api/working-memory", params={"focus": "nvda"})
    assert on.status_code == 200
    body = on.json()
    assert body["focus"] == "NVDA"
    assert "Rates scare in flows." in body["text"]
    assert "[FOCUS — NVDA]" in body["text"]
    assert "2 on watchlist" in body["text"]


def test_manual_market_state_refuses_live_data_keys_and_other_sources(tmp_path: Path, monkeypatch) -> None:
    _enable_memory(monkeypatch)
    mem = AgentMemoryService(MemoryStore(tmp_path / "mem.sqlite3"))
    reset_agent_memory_service_for_tests(mem)
    service = TerraFinAgentService()
    for kwargs in (
        {"key": "fear_greed", "claim": "Fear & Greed at 55."},
        {"key": "geopolitics", "claim": "Geopolitics theme.", "source": "newsletter"},
    ):
        with pytest.raises(ValueError):
            service.put_market_state(horizon="theme", **kwargs)
    assert mem.store.list_market_state(status=None) == []


def test_mirror_sends_a_superseded_row_marked_superseded(tmp_path: Path, monkeypatch) -> None:
    sent: list[list[dict]] = []

    def fake_mirror(rows):
        sent.append(rows)
        return {"mirrored": True, "count": len(rows)}

    monkeypatch.setattr("TerraFin.agent.memory.service.mirror_configured", lambda: True)
    monkeypatch.setattr("TerraFin.agent.memory.service.mirror_upsert", fake_mirror)
    mem = AgentMemoryService(MemoryStore(tmp_path / "mem.sqlite3"))
    first = mem.put_market_state(horizon="theme", key="geopolitics", claim="Old claim.")["item"]
    second = mem.put_market_state(horizon="theme", key="geopolitics", claim="New claim.")["item"]

    assert [row["id"] for row in sent[0]] == [first["id"]]
    assert {row["id"]: row["status"] for row in sent[1]} == {first["id"]: "superseded", second["id"]: "active"}
    assert mem.store.export_unmirrored() == []


def _enable_research(monkeypatch) -> None:
    _enable_memory(monkeypatch)
    monkeypatch.setenv(DEEPRESEARCH_ENABLED_ENV, "1")


def _research_marker(
    task_id: str, *, status: str = "ok", title: str = "NVDA Q3 2026 revenue up 94% to $35.1B"
) -> dict:
    return {
        "taskId": task_id,
        "capabilityName": "deep_research",
        "inputPayload": {"question": "Is NVDA worth $200?"},
        "result": {
            "question": "Is NVDA worth $200?",
            "title": title,
            "report": "Revenue was $35.1B.",
            "status": status,
            "focus": "NVDA",
        },
    }


def _finish_research_task(loop, session_id: str, task_id: str, status: str = "ok") -> None:
    """The runtime's own completion step for a deep_research task, with no user message after it."""
    marker = _research_marker(task_id, status=status)
    task = SimpleNamespace(
        task_id=task_id, origin_tool_call_id=None, capability_name="deep_research", input_payload=marker["inputPayload"]
    )
    loop.runtime._record_pending_completion(session_id, task=task, result=marker["result"])


def test_research_completion_leaves_one_pointer_and_a_rerun_supersedes_it(tmp_path: Path, monkeypatch) -> None:
    _enable_research(monkeypatch)
    mem = AgentMemoryService(MemoryStore(tmp_path / "mem.sqlite3"), capture_model=_capture_model({}))
    reset_agent_memory_service_for_tests(mem)
    loop = _memory_loop(_CaptureModel())
    session = loop.create_session(agent_name=DEFAULT_HOSTED_AGENT_NAME)

    # The pointer is written when the task finishes, before the session sends anything.
    _finish_research_task(loop, session.session_id, "task_a")
    first = mem.store.list_research_notes(status="active")
    assert [(note.task_id, note.tickers, note.report_status) for note in first] == [("task_a", ["NVDA"], "ok")]

    # Delivering the completion on the next message writes no second pointer.
    loop.submit_user_message(session.session_id, "thanks")
    assert [note.id for note in mem.store.list_research_notes(status=None)] == [first[0].id]

    _finish_research_task(loop, session.session_id, "task_b", status="partial")
    active = mem.store.list_research_notes(status="active")
    assert [(note.task_id, note.report_status) for note in active] == [("task_b", "partial")]
    assert active[0].supersedes_id == first[0].id
    assert [note.task_id for note in mem.store.list_research_notes(status="superseded")] == ["task_a"]


def test_research_completion_writes_nothing_unless_usable_and_both_flags_on(tmp_path: Path, monkeypatch) -> None:
    from TerraFin.agent.memory.hook import MemoryTurnHook

    mem = AgentMemoryService(MemoryStore(tmp_path / "mem.sqlite3"))
    reset_agent_memory_service_for_tests(mem)
    hook = MemoryTurnHook(runtime=None)  # type: ignore[arg-type]

    _enable_research(monkeypatch)
    for status in ("synthesis-failed", "all-blocked"):
        marker = _research_marker("task_x", status=status)
        hook.after_completion("s1", marker, marker["result"])
    empty = _research_marker("task_e")
    empty["result"]["report"] = ""
    hook.after_completion("s1", empty, empty["result"])
    failed = {"taskId": "task_f", "capabilityName": "deep_research", "result": {"error": "Cancellation requested."}}
    hook.after_completion("s1", failed, failed["result"])
    hook.after_completion("s1", {"taskId": "task_n", "capabilityName": "deep_research"}, None)
    other = _research_marker("task_o") | {"capabilityName": "guru_consult"}
    hook.after_completion("s1", other, other["result"])

    for flag in (MEMORY_ENABLED_ENV, DEEPRESEARCH_ENABLED_ENV):
        _enable_research(monkeypatch)
        monkeypatch.setenv(flag, "0")
        marker = _research_marker("task_" + flag)
        hook.after_completion("s1", marker, marker["result"])

    assert mem.store.list_research_notes(status=None) == []


def test_research_finished_before_a_reset_leaves_no_pointer(tmp_path: Path, monkeypatch) -> None:
    from TerraFin.agent.memory.hook import MemoryTurnHook

    _enable_research(monkeypatch)
    mem = AgentMemoryService(MemoryStore(tmp_path / "mem.sqlite3"))
    reset_agent_memory_service_for_tests(mem)
    hook = MemoryTurnHook(runtime=None)  # type: ignore[arg-type]
    before = _research_marker("task_before") | {"completedAt": utc_now().isoformat()}

    mem.reset()
    after = _research_marker("task_after") | {"completedAt": utc_now().isoformat()}
    hook.after_completion("s1", before, before["result"])
    hook.after_completion("s1", after, after["result"])

    assert [note.task_id for note in mem.store.list_research_notes(status=None)] == ["task_after"]


def test_research_note_holds_no_numbers_or_question_text(tmp_path: Path, monkeypatch) -> None:
    _enable_research(monkeypatch)
    mem = AgentMemoryService(MemoryStore(tmp_path / "mem.sqlite3"))
    marker = _research_marker("task_a")
    mem.record_research_note(
        task_id="task_a",
        question=marker["result"]["question"],
        ticker="nvda",
        title=marker["result"]["title"],
        tickers=["nvda", "NVDA", "TSM"],
        report_status="ok",
    )

    row = mem.store.export_unmirrored()[0]
    assert set(row) == {
        "id",
        "compartment",
        "key",
        "task_id",
        "question_hash",
        "title",
        "tickers",
        "report_status",
        "as_of",
        "status",
        "supersedes_id",
        "updated_at",
    }
    assert row["title"] == "NVDA Q revenue up to"
    assert row["tickers"] == ["NVDA", "TSM"]
    content = str({key: row[key] for key in ("key", "task_id", "question_hash", "title", "tickers", "report_status")})
    assert "200" not in content and "35.1" not in content and "worth" not in content


def test_projection_shows_two_research_pointers_for_the_focus_under_budget(tmp_path: Path, monkeypatch) -> None:
    _enable_research(monkeypatch)
    mem = AgentMemoryService(MemoryStore(tmp_path / "mem.sqlite3"))
    for index, question in enumerate(("margins", "valuation", "capex")):
        mem.record_research_note(
            task_id=f"task_{index}",
            question=question,
            ticker="NVDA",
            title=f"NVDA {question}",
            tickers=["NVDA"],
            report_status="ok",
        )
    mem.record_research_note(
        task_id="task_tsm", question="fabs", ticker="TSM", title="TSM fabs", tickers=["TSM"], report_status="ok"
    )

    text = project_working_memory(mem.store, focus_ticker="NVDA")
    research = [line for line in text.splitlines() if line.startswith("research (")]
    assert len(research) == 2 and all("NVDA" in line for line in research)
    assert "TSM fabs" not in text
    assert len(text) <= DEFAULT_WORKING_MEMORY_CHAR_BUDGET
    assert [note["task_id"] for note in mem.memory_get("TSM")["research_notes"]] == ["task_tsm"]

    monkeypatch.setenv(DEEPRESEARCH_ENABLED_ENV, "0")
    assert "research (" not in project_working_memory(mem.store, focus_ticker="NVDA")


def test_research_pointers_drop_before_focus_when_the_projection_is_near_budget(tmp_path: Path, monkeypatch) -> None:
    _enable_research(monkeypatch)
    mem = AgentMemoryService(MemoryStore(tmp_path / "mem.sqlite3"))
    claim = (
        "Rate-cut expectations keep pulling capital into large-cap growth while breadth stays narrow "
        "and small caps lag the index on every bounce this quarter"
    )
    for horizon, count in _HORIZON_CAPS.items():
        for index in range(count):
            mem.store.put_market_state(MarketStateItem(horizon=horizon, key=f"{horizon}_{index}", claim=claim))
    mem.store.put_holding(Holding(symbol="NVDA", cost_basis=120, size_hint="core position"))
    for index in range(2):
        mem.record_research_note(
            task_id=f"task_{index}",
            question=f"q{index}",
            ticker="NVDA",
            title="NVDA data-center demand, hyperscaler capex and export-control exposure review long",
            tickers=["NVDA"],
            report_status="ok",
        )

    on = project_working_memory(mem.store, focus_ticker="NVDA", watchlist_symbols=["NVDA", "AAPL"])
    monkeypatch.setenv(DEEPRESEARCH_ENABLED_ENV, "0")
    off = project_working_memory(mem.store, focus_ticker="NVDA", watchlist_symbols=["NVDA", "AAPL"])

    assert len(off) > DEFAULT_WORKING_MEMORY_CHAR_BUDGET - 300
    assert "[FOCUS — NVDA]" in on and "holding: NVDA" in on and "interest: on watchlist" in on
    assert "truncated" not in on
    assert len(on) <= DEFAULT_WORKING_MEMORY_CHAR_BUDGET


def test_forget_interest_hides_the_note_and_keeps_the_rest(tmp_path: Path, monkeypatch) -> None:
    _enable_memory(monkeypatch)
    mem = AgentMemoryService(MemoryStore(tmp_path / "mem.sqlite3"))
    reset_agent_memory_service_for_tests(mem)
    monkeypatch.setattr(
        "TerraFin.agent.service.service.get_watchlist_service",
        lambda: SimpleNamespace(get_watchlist_snapshot=lambda: [{"symbol": "SMR"}, {"symbol": "NET"}]),
    )
    service = TerraFinAgentService()
    with pytest.raises(ValueError, match="not on the watchlist"):
        service.remember_interest("IONQ", why="off the list")
    service.remember_interest("SMR", why="Thornfield permit")
    service.remember_interest("NET", why="Halcyon rollout")
    assert service.forget_interest("smr")["forgotten"] is True
    assert service.forget_interest("SMR")["forgotten"] is False
    assert [n["symbol"] for n in service.interests_snapshot()["interest_notes"]] == ["NET"]
    assert service.memory_get("SMR")["interest_note"] is None
    assert [n.status for n in mem.store.list_interest_notes(status=None, symbol="SMR")] == ["forgotten"]


def test_remember_interest_refuses_when_off_and_when_the_watchlist_cannot_be_read(tmp_path: Path, monkeypatch) -> None:
    from TerraFin.agent.tools.adapter import TerraFinHostedToolAdapter

    reads: list[str] = []

    class _Unreadable:
        config = SimpleNamespace(uri="mongodb://configured")

        def get_watchlist_snapshot(self):
            reads.append("read")
            return [{"symbol": "AAPL"}]

        def is_backend_configured(self):
            return False

    monkeypatch.setattr("TerraFin.agent.service.service.get_watchlist_service", lambda: _Unreadable())
    reset_agent_memory_service_for_tests(AgentMemoryService(MemoryStore(tmp_path / "mem.sqlite3")))
    service = TerraFinAgentService()

    # Memory off is refused before the watchlist is read, so the route answers 503.
    _disable_memory(monkeypatch)
    with pytest.raises(AgentMemoryDisabledError):
        service.remember_interest("SMR", why="Thornfield permit")
    assert reads == []

    # A configured backend that did not answer serves a fallback list, which must not refuse a watched name.
    _enable_memory(monkeypatch)
    with pytest.raises(ValueError, match="could not be read") as refused:
        service.remember_interest("SMR", why="Thornfield permit")

    # The refusal reaches the model as a tool result, not as an error that ends the turn.
    def classify(name: str, side_effecting: bool, error: Exception):
        tool = SimpleNamespace(name=name, side_effecting=side_effecting)
        return TerraFinHostedToolAdapter._classify_tool_error(None, tool, {}, error)  # type: ignore[arg-type]

    disposition = classify("remember_interest", True, refused.value)
    assert disposition is not None and not disposition.expose_to_user
    assert disposition.code == "memory_write_refused" and "Nothing was saved" in disposition.model_hint
    # A read tool's error is not reported as a refused write.
    read = classify("memory_get", False, ValueError("symbol is required"))
    assert read is None or read.code != "memory_write_refused"


def test_retire_market_claim_supersedes_with_no_successor(tmp_path: Path, monkeypatch) -> None:
    _enable_memory(monkeypatch)
    mem = AgentMemoryService(MemoryStore(tmp_path / "mem.sqlite3"))
    reset_agent_memory_service_for_tests(mem)
    service = TerraFinAgentService()
    today = utc_now().date().isoformat()
    service.put_market_state(horizon="theme", key="TECH_AI", claim="AI capex leads.", as_of=today, source="manual")
    service.put_market_state(horizon="tactical", key="JOBS", claim="Payrolls missed.", as_of=today, source="manual")
    assert service.retire_market_claim("theme", "TECH_AI")["retired"] is True
    assert service.retire_market_claim("tactical", "TECH_AI")["retired"] is False
    assert [i["key"] for i in service.market_state()["items"]] == ["JOBS"]
    retired = mem.store.list_market_state(status="superseded")
    assert [i.key for i in retired] == ["TECH_AI"]
    assert "AI capex leads" not in mem.working_memory_text()
    with pytest.raises(ValueError):
        service.retire_market_claim("weekly", "JOBS")


def test_claims_past_their_expiry_age_retire_before_any_read(tmp_path: Path, monkeypatch) -> None:
    from datetime import timedelta

    _enable_memory(monkeypatch)
    mem = AgentMemoryService(MemoryStore(tmp_path / "mem.sqlite3"))
    today = utc_now().astimezone().date()

    def put(horizon, key, age):
        day = (today - timedelta(days=age)).isoformat()
        mem.store.put_market_state(MarketStateItem(horizon=horizon, key=key, claim=f"{key} claim", as_of=day, source="newsletter"))

    put("tactical", "OLD_TACTICAL", _EXPIRE_AGE_DAYS["tactical"] + 1)
    put("tactical", "STALE_TACTICAL", _MAX_AGE_DAYS["tactical"] + 1)
    put("theme", "TECH_OLD", _EXPIRE_AGE_DAYS["theme"] + 1)
    put("structural", "SECTOR_LONG", 400)
    keys = {item["key"] for item in mem.market_state()["items"]}
    assert keys == {"STALE_TACTICAL", "SECTOR_LONG"}
    note = mem.working_memory_text()
    assert "STALE_TACTICAL claim" in note and "[stale]" in note and "OLD_TACTICAL claim" not in note
    assert {i.key for i in mem.store.list_market_state(status="superseded")} == {"OLD_TACTICAL", "TECH_OLD"}


def test_research_pointers_past_their_expiry_age_retire_before_any_read(tmp_path: Path, monkeypatch) -> None:
    from datetime import timedelta

    _enable_memory(monkeypatch)
    today = utc_now().astimezone().date()
    readers = {
        "memory_get": lambda mem: mem.memory_get("NVDA"),
        "working_memory_text": lambda mem: mem.working_memory_text(focus_ticker="NVDA"),
        "research_notes": lambda mem: mem.research_notes(),
        "market_state": lambda mem: mem.market_state(),
    }
    for name, read in readers.items():
        mem = AgentMemoryService(MemoryStore(tmp_path / f"{name}.sqlite3"))
        for task_id, age in (("task_old", _RESEARCH_EXPIRE_DAYS + 1), ("task_edge", _RESEARCH_EXPIRE_DAYS)):
            day = (today - timedelta(days=age)).isoformat()
            mem.store.put_research_note(
                ResearchNote(task_id=task_id, question_hash=task_id, title=f"{task_id} title", tickers=["NVDA"], as_of=day)
            )
        read(mem)
        assert [n.task_id for n in mem.store.list_research_notes(status="superseded")] == ["task_old"], name
        assert [n.task_id for n in mem.store.list_research_notes(status="active")] == ["task_edge"], name


def test_market_state_tool_skips_live_data_rows_as_the_note_does(tmp_path: Path) -> None:
    mem = AgentMemoryService(MemoryStore(tmp_path / "mem.sqlite3"))
    today = utc_now().astimezone().date().isoformat()
    for key in ("fear_greed", "session_tape", "JOBS"):
        mem.store.put_market_state(MarketStateItem(horizon="tactical", key=key, claim=f"{key} claim", as_of=today, source="newsletter"))
    assert [item["key"] for item in mem.market_state()["items"]] == ["JOBS"]
    assert mem.market_state()["count"] == 1


def test_memory_tool_names_are_the_capabilities_that_need_memory() -> None:
    def source(handler) -> str:
        try:
            return inspect.getsource(handler)
        except (OSError, TypeError):
            return ""

    registry = build_default_capability_registry(TerraFinAgentService(), chart_opener=_fake_chart_opener)
    needs_memory = {
        capability.name for capability in registry.list() if "self._memory()" in source(capability.handler)
    }
    assert needs_memory == MEMORY_TOOL_NAMES


def test_projector_horizon_tables_cover_the_market_horizons() -> None:
    assert set(_HORIZON_CAPS) == set(MARKET_HORIZONS)
    assert set(_MAX_AGE_DAYS) <= set(MARKET_HORIZONS)
    assert set(_EXPIRE_AGE_DAYS) == set(_MAX_AGE_DAYS)
    assert all(_EXPIRE_AGE_DAYS[h] > _MAX_AGE_DAYS[h] for h in _MAX_AGE_DAYS)


def test_tool_contract_horizons_are_the_market_horizons() -> None:
    from TerraFin.agent.contracts.tool_contracts import HOSTED_TOOL_CONTRACTS

    for name in ("market_state", "put_market_state", "retire_market_claim"):
        horizon = HOSTED_TOOL_CONTRACTS[name]["input_schema"]["properties"]["horizon"]
        assert tuple(horizon["enum"]) == MARKET_HORIZONS


def test_capture_prompt_offers_every_action_and_size_the_parser_keeps() -> None:
    from TerraFin.agent.memory import extractor

    for word in extractor._ACTIONS | extractor._SIZES:
        assert f'"{word}"' in extractor._PROMPT


def test_frontend_reads_the_metadata_keys_and_actions_the_hook_writes() -> None:
    from TerraFin.agent.memory import hook

    memory_ts = (
        Path(__file__).resolve().parents[2] / "src/TerraFin/interface/frontend/src/agent/memory.ts"
    ).read_text(encoding="utf-8")
    assert f"metadata?.{hook.CAPTURED_MEMORY_METADATA_KEY}" in memory_ts
    results = (
        {"closed": True, "symbol": "NVDA"},
        {"holding": {"symbol": "NVDA"}, "added_fill": {"shares": 10}},
        {"holding": {}},
    )
    actions = [hook._captured_ref(result)["action"] for result in results]
    assert actions == ["closed", "added", "recorded"]
    for action in actions:
        assert f"  {action}: '" in memory_ts
