"""Capability dataclass, registry, and the default-registry builder.

`TerraFinCapability` wraps a handler function with focus / artifact
metadata; `TerraFinCapabilityRegistry` is the lookup surface used by
contexts and the hosted runtime. `build_default_capability_registry`
materialises every TerraFin capability the agent service exposes.
"""

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from inspect import signature
from typing import TYPE_CHECKING, Any

from .artifacts import (
    ArtifactBuilder,
    CapabilityHandler,
    FocusExtractor,
    TerraFinArtifact,
    _dedupe,
)
from .focus import (
    _chart_artifact,
    _chart_focus,
    _economic_focus,
    _focus_from_input_keys,
    _resolve_focus,
)


if TYPE_CHECKING:
    from ..service import TerraFinAgentService
    from .context import TerraFinAgentContext
    from .tasks import TerraFinTaskContext


# The allowed values of `TerraFinCapability.category`, in display order, mapped
# to the heading the generated docs print. Group by the question an investor
# is asking, not by data provider.
CAPABILITY_CATEGORIES: Mapping[str, str] = {
    "market_macro": "Market, macro and news",
    "fundamentals_valuation": "Company fundamentals and valuation",
    "filings_research": "Filings (SEC, DART) and research",
    "sentiment_regime": "Sentiment, risk and market regime",
    "screening_patterns": "Screening and patterns",
    "portfolio_memory": "Portfolio and watchlist",
    "investor_personas": "Investor personas",
    "charts_session": "Charts and session",
}


@dataclass(frozen=True, slots=True)
class TerraFinCapability:
    name: str
    description: str
    handler: CapabilityHandler
    focus_extractor: FocusExtractor | None = None
    artifact_builder: ArtifactBuilder | None = None
    side_effecting: bool = False
    backgroundable: bool = False
    # When true, only the background `start_<cap>_task` tool is exposed to the
    # model; the synchronous tool variant is suppressed so the model cannot run
    # this capability inline and block the conversation. The capability still
    # exists in the registry (runtime.start_task / direct invocation work).
    # Implies `backgroundable`.
    background_only: bool = False
    # Optional metadata consumed by the agent-artefacts generator (Part E of
    # the single-source-of-truth refactor) and by `terrafin-agent
    # capabilities`. All default-None / empty so existing registrations stay
    # valid without changes; the generator validates that public capabilities
    # populate `summary` + `http_route_path` + `response_model_name`.
    summary: str | None = None
    cli_subcommand_name: str | None = None
    http_route_path: str | None = None
    response_model_name: str | None = None
    examples: tuple[str, ...] = ()
    # A key of `CAPABILITY_CATEGORIES`. The generated docs and `deep_research`'s data tools read it.
    category: str | None = None
    # Set only when a read-only route still needs a request body too large for a query string.
    http_method_override: str | None = None

    @property
    def http_method(self) -> str:
        """A side-effecting route takes POST, so a cross-site GET or a link prefetch cannot write."""
        if self.http_method_override:
            return self.http_method_override
        return "POST" if self.side_effecting else "GET"

    def extract_focus(self, inputs: Mapping[str, Any], payload: Mapping[str, Any]) -> tuple[str, ...]:
        if self.focus_extractor is None:
            return ()
        return tuple(_dedupe(self.focus_extractor(inputs, payload)))

    def build_artifact(
        self,
        session_id: str,
        inputs: Mapping[str, Any],
        payload: Mapping[str, Any],
    ) -> TerraFinArtifact | None:
        if self.artifact_builder is None:
            return None
        return self.artifact_builder(session_id, self.name, inputs, payload)


class TerraFinCapabilityRegistry:
    def __init__(self, capabilities: Iterable[TerraFinCapability] | None = None) -> None:
        self._capabilities: dict[str, TerraFinCapability] = {}
        if capabilities is not None:
            for capability in capabilities:
                self.register(capability)

    def register(self, capability: TerraFinCapability) -> TerraFinCapability:
        if capability.name in self._capabilities:
            raise ValueError(f"Capability already registered: {capability.name}")
        self._capabilities[capability.name] = capability
        return capability

    def get(self, name: str) -> TerraFinCapability:
        try:
            return self._capabilities[name]
        except KeyError as exc:  # pragma: no cover - defensive branch
            raise KeyError(f"Unknown TerraFin capability: {name}") from exc

    def list(self) -> tuple[TerraFinCapability, ...]:
        return tuple(self._capabilities.values())

    def names(self) -> tuple[str, ...]:
        return tuple(self._capabilities)

    def invoke(
        self,
        capability_name: str,
        *,
        context: "TerraFinAgentContext | None" = None,
        progress_reporter: Callable[[str], None] | None = None,
        task_context: "TerraFinTaskContext | None" = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        capability = self.get(capability_name)
        handler_kwargs = dict(kwargs)
        # Inject the runtime-provided progress reporter and task context only for
        # handlers that accept a `progress` or `task` parameter. Both stay out of
        # `kwargs`, so recorded inputs never carry them.
        parameters = signature(capability.handler).parameters
        if progress_reporter is not None and "progress" in parameters:
            handler_kwargs["progress"] = progress_reporter
        if task_context is not None and "task" in parameters:
            handler_kwargs["task"] = task_context
        payload = capability.handler(**handler_kwargs)
        if not isinstance(payload, dict):
            raise TypeError(f"Capability '{capability_name}' must return a dict payload.")
        if context is not None:
            context._record_capability_result(capability, inputs=kwargs, payload=payload)
        return payload


def build_default_capability_registry(
    service: "TerraFinAgentService | None" = None,
    *,
    chart_opener: Callable[..., dict[str, Any]] | None = None,
) -> "TerraFinCapabilityRegistry":
    from ..service import TerraFinAgentService
    from .deep_research_capability import build_deep_research_handler

    if chart_opener is None:
        from ..cli.tasks import open_chart as default_open_chart

    resolved_service = service or TerraFinAgentService()
    resolved_chart_opener = chart_opener or default_open_chart

    registry = TerraFinCapabilityRegistry(
        [
            TerraFinCapability(
                name="resolve",
                category="market_macro",
                description="Resolve a free-form market or macro query into TerraFin routing.",
                handler=resolved_service.resolve,
                focus_extractor=_resolve_focus,
                summary="Resolve a free-form query into a TerraFin route.",
                cli_subcommand_name="resolve",
                http_route_path="/agent/api/resolve",
                response_model_name="ResolveResponse",
            ),
            TerraFinCapability(
                name="indicator_search",
                category="market_macro",
                description=(
                    "Search the indicator catalog by substring to find what a market or "
                    "macro series is called here. Use before market_data when the exact "
                    "name is unknown — resolve matches exact names only."
                ),
                handler=resolved_service.indicator_search,
                focus_extractor=_focus_from_input_keys("query"),
                summary="Find an indicator's catalog name by substring.",
                cli_subcommand_name="indicator-search",
                http_route_path="/agent/api/indicator-search",
                response_model_name="IndicatorSearchResponse",
            ),
            TerraFinCapability(
                name="market_data",
                category="market_macro",
                description=(
                    "Fetch chart-ready market data for a single asset. Weekly and longer views "
                    "average 52-Week Highs, Net Breadth and NBER Recession Indicator over the "
                    "period. Other line series keep the period's last value."
                ),
                handler=resolved_service.market_data,
                focus_extractor=_focus_from_input_keys("name"),
                backgroundable=True,
                summary="Chart-ready OHLC time series for one asset.",
                cli_subcommand_name="market-data",
                http_route_path="/agent/api/market-data",
                response_model_name="MarketDataResponse",
            ),
            TerraFinCapability(
                name="indicators",
                category="market_macro",
                description="Compute chart-matching technical indicators for a single asset.",
                handler=resolved_service.indicators,
                focus_extractor=_focus_from_input_keys("name"),
                backgroundable=True,
                summary="Chart-matching technical indicators for one asset.",
                cli_subcommand_name="indicators",
                http_route_path="/agent/api/indicators",
                response_model_name="IndicatorsResponse",
            ),
            TerraFinCapability(
                name="patterns",
                category="screening_patterns",
                description="Evaluate every named market pattern (MA20_GOLDEN_CROSS, MINERVINI_TEMPLATE, 52W_NEW_HIGH, etc.) against the latest bar of a single asset and return whichever patterns currently match.",
                handler=resolved_service.patterns,
                focus_extractor=_focus_from_input_keys("name"),
                backgroundable=True,
                summary="Named market patterns matching the latest bar for one asset.",
                cli_subcommand_name="patterns",
                http_route_path="/agent/api/patterns",
                response_model_name="PatternsResponse",
            ),
            TerraFinCapability(
                name="news",
                category="market_macro",
                description=(
                    "Recent headlines for a ticker or free-form query — the "
                    "'why now' behind a move. Use it to find or confirm a "
                    "CATALYST instead of inferring one.\n"
                    "\n"
                    "Pass `ticker` for a symbol, or `query` for a theme or "
                    "company name (a plain company name usually beats the "
                    "symbol for coverage). `days` is the trailing window "
                    "(1-90, default 7) and `limit` caps returned items "
                    "(1-100, default 25).\n"
                    "\n"
                    "HEADLINES ONLY — title, publish date, publisher, and a "
                    "link. Article bodies are never fetched, so do not claim "
                    "to have read an article. `url` is a news.google.com "
                    "REDIRECT, not the publisher's canonical address; follow it "
                    "if you need the real page. `headline` is `title` with the "
                    "trailing ' - Publisher' suffix removed.\n"
                    "\n"
                    "`fetchedAt` is when TerraFin fetched the feed, not the "
                    "window itself — a cached or stale-served response reports "
                    "its real vintage, so it can lag today. `null` means the "
                    "vintage is unknown (an entry cached before the field "
                    "existed).\n"
                    "\n"
                    "LIMITS: matching is keyword-based, so results include "
                    "same-name companies and passing mentions — read the "
                    "publisher and headline before treating an item as "
                    "material. A week on a large cap routinely matches ~100 "
                    "headlines; `warnings` says when the list was truncated. An "
                    "unreachable feed returns zero items with a warning rather "
                    "than an error, so an empty list means 'nothing found or "
                    "feed unavailable', never 'no news happened'.\n"
                    "\n"
                    "For dated corporate events prefer `sec_filings` (an 8-K "
                    "near an unexplained move is the harder evidence) and "
                    "`calendar_events`; use this for the narrative around them."
                ),
                handler=resolved_service.news,
                focus_extractor=_focus_from_input_keys("ticker"),
                backgroundable=True,
                summary="Recent headlines for a ticker or query (metadata only).",
                http_route_path="/agent/api/news",
                response_model_name="NewsResponse",
            ),
            TerraFinCapability(
                name="consensus",
                category="fundamentals_valuation",
                description=(
                    "Forward analyst consensus for one ticker: EPS and revenue "
                    "estimate levels, ESTIMATE REVISIONS, and price targets. "
                    "Use it to answer 'what does the market already expect?' "
                    "with observable data before claiming a variant view.\n"
                    "\n"
                    "REVISIONS. `revisions[]` carries up/down analyst counts "
                    "over the last 7 and 30 days per period, plus `net30d` and "
                    "`direction30d` ('up'/'down'/'flat'). The 30-day window "
                    "INCLUDES the 7-day one — do not add them. An estimate LEVEL "
                    "says where consensus sits; the revision DIRECTION says "
                    "which way it is moving, and it is dated, so it is "
                    "checkable later.\n"
                    "\n"
                    "DO NOT READ REVISIONS AS 'NOT YET PRICED IN'. Sell-side "
                    "analysts revise toward the tape, so price usually LEADS the "
                    "revision — that is post-earnings-announcement drift and "
                    "revision momentum, among the most documented anomalies in "
                    "the literature. 'Estimates are being revised up' is closer "
                    "to a momentum signal than to evidence the market has missed "
                    "something, and up-revision regimes are exactly when the "
                    "drift is already being paid. Use this to record what "
                    "consensus said and when, and to see whether 'consensus' is "
                    "even a coherent number (see `dispersion`) — not as proof "
                    "that a thesis is contrarian.\n"
                    "\n"
                    "`asOf` is the date WE fetched, not the vintage of the "
                    "estimates themselves; upstream provides no estimate "
                    "timestamp.\n"
                    "\n"
                    "A tiny `analystCount` makes `direction30d` near-meaningless "
                    "— one analyst revising up renders identically to fifteen. "
                    "Read the count before quoting the direction.\n"
                    "\n"
                    "`dispersion` on each estimate row is (high-low)/|avg| — when "
                    "it is wide, 'consensus' is an average over genuinely "
                    "different views, so a differentiated thesis has to beat the "
                    "range, not the midpoint. Near break-even it is a "
                    "denominator artifact, not disagreement: an avg of 0.01 with "
                    "a -0.5..+0.3 range yields ~80. Sanity-check `avg` before "
                    "quoting a large dispersion.\n"
                    "\n"
                    "PERIOD KEYS are relative: '0q' current quarter, '+1q' next "
                    "quarter, '0y' current fiscal year, '+1y' next.\n"
                    "\n"
                    "COVERAGE — read the flags, not just `hasCoverage`. An empty "
                    "payload has several possible causes and upstream reports "
                    "them identically, so NEVER state 'this ticker has no "
                    "analyst coverage':\n"
                    "- `upstreamFailed` — nothing came back at all. Either a "
                    "symbol without estimates (indices, ETFs) or a rate-limited "
                    "endpoint. `quoteTypeHint` may say INDEX/ETF, but it is "
                    "recovered from endpoints that stay up when the estimate "
                    "endpoint is down, so it is a hint, never proof.\n"
                    "- `estimatesMissing` — other surfaces responded but every "
                    "estimate surface was empty: an uncovered symbol or a "
                    "partial failure.\n"
                    "- `cacheTier` — 'stale' or 'fallback' means the numbers are "
                    "not fresh.\n"
                    "An empty field always means 'unknown', never 'neutral'. "
                    "`growth` and `upsideToMeanPct` "
                    "are the provider's own figures; `growth` is a fraction, "
                    "`upsideToMeanPct` is already a percent."
                ),
                handler=resolved_service.consensus,
                focus_extractor=_focus_from_input_keys("ticker"),
                backgroundable=True,
                summary="Forward EPS/revenue consensus, revisions, and price targets.",
                http_route_path="/agent/api/consensus",
                response_model_name="ConsensusResponse",
            ),
            TerraFinCapability(
                name="pattern_scan",
                category="screening_patterns",
                description=(
                    "Sweep MANY symbols for pattern triggers in one call — the "
                    "cross-sectional counterpart to `patterns`, which checks a "
                    "single ticker. Use this to SOURCE candidates (what is "
                    "breaking out / breaking down right now) rather than to "
                    "verify a name you already have.\n"
                    "\n"
                    "SYMBOL SET: defaults to the user's whole watchlist. Pass "
                    "`group` for one watchlist tag, or `tickers` (comma-separated "
                    "or a list) to sweep an arbitrary set that need not be on the "
                    "watchlist.\n"
                    "\n"
                    "Patterns evaluated per symbol: the close-vs-MA cross grid "
                    "(MA20/60/120/200 daily and MA20/60/120 weekly, golden and "
                    "death), 52W_NEW_HIGH, 52W_NEW_LOW, WEEKLY_NEW_HIGH, "
                    "WEEKLY_NEW_LOW, MINERVINI_TEMPLATE, RSI_OVERBOUGHT, "
                    "RSI_OVERSOLD and their WEEKLY_ counterparts, and "
                    "WEEKLY_VOLUME_DRYUP.\n"
                    "\n"
                    "SEVERITY: no pattern currently emits 'low', so "
                    "`severity_min='low'` and `'medium'` return the same set. "
                    "`'high'` narrows to exactly {52W_NEW_HIGH, 52W_NEW_LOW, "
                    "WEEKLY_NEW_HIGH, WEEKLY_NEW_LOW, MINERVINI_TEMPLATE, "
                    "WEEKLY_RSI_OVERBOUGHT, WEEKLY_RSI_OVERSOLD}. "
                    "Expect roughly 1-2 signals per symbol per scan, "
                    "not a flood.\n"
                    "\n"
                    "COVERAGE: `requested` is the symbol count asked for, "
                    "`scanned` how many were actually fetched and evaluated, and "
                    "`failed` the difference — a rate-limited sweep can scan far "
                    "fewer than requested, so check `failed` before reporting "
                    "'nothing is triggering'. `matched` is the pre-truncation hit "
                    "count; `returned` may be smaller when `limit` clips the "
                    "list (`truncated` says so).\n"
                    "\n"
                    "COST: one price history fetch per symbol. Cache reads run "
                    "8-way concurrently, but cold downloads are serialised by a "
                    "process-wide lock, so a cold sweep of hundreds of symbols "
                    "takes minutes and will slow other price requests in the "
                    "same process — prefer `start_pattern_scan_task` and keep "
                    "`tickers` under a few dozen for interactive calls."
                ),
                handler=resolved_service.pattern_scan,
                backgroundable=True,
                summary="Sweep a watchlist group or ticker list for pattern triggers.",
                http_route_path="/agent/api/pattern-scan",
                response_model_name="PatternScanResponse",
            ),
            TerraFinCapability(
                name="market_snapshot",
                category="market_macro",
                description=(
                    "Fetch a compact market snapshot for a single asset. "
                    "Response carries `asof` (ISO date of the last bar served) "
                    "so callers can detect a stale-by-one-session payload. "
                    "Pass `force_refresh=true` only when serving time-sensitive "
                    "snapshots (e.g. mid-session quote, freshly-closed bar that "
                    "may still be cached from the prior session); default false "
                    "keeps the cache hot to avoid hammering upstream. Only "
                    "yfinance-backed names (indices, raw tickers, VIX/VVIX/SKEW/"
                    "MOVE/Treasury yields) honor the flag; composite/private "
                    "indicators (Vol Regime, VVIX/VIX Ratio, Fear & Greed, Net "
                    "Breadth, CAPE, Trailing-Forward P/E Spread, SPX GEX) "
                    "ignore it."
                ),
                handler=resolved_service.market_snapshot,
                focus_extractor=_focus_from_input_keys("name"),
                backgroundable=True,
                summary="Compact market snapshot for one asset.",
                cli_subcommand_name="snapshot",
                http_route_path="/agent/api/market-snapshot",
                response_model_name="MarketSnapshotResponse",
            ),
            TerraFinCapability(
                name="lppl_analysis",
                category="sentiment_regime",
                description="Run LPPL bubble analysis for a single asset.",
                handler=resolved_service.lppl_analysis,
                focus_extractor=_focus_from_input_keys("name"),
                backgroundable=True,
                summary="LPPL bubble analysis (super-exponential growth + log-periodic oscillation detection).",
                cli_subcommand_name="lppl",
                http_route_path="/agent/api/lppl",
                response_model_name="LPPLAnalysisResponse",
            ),
            TerraFinCapability(
                name="company_info",
                category="fundamentals_valuation",
                description="Fetch company profile and valuation fields for a ticker. `dividendYield` is in percent.",
                handler=resolved_service.company_info,
                focus_extractor=_focus_from_input_keys("ticker"),
                summary="Company profile and valuation fields for a ticker.",
                cli_subcommand_name="company",
                http_route_path="/agent/api/company",
                response_model_name="CompanyInfoResponse",
            ),
            TerraFinCapability(
                name="etf_profile",
                category="fundamentals_valuation",
                description=(
                    "Fetch an ETF's fee, size, yield and largest holdings (at most 10), each with "
                    "its 1M and 3M return and distance from its 52-week high. `coveragePct` is the "
                    "share of the fund those holdings make up: never present them as the whole "
                    "fund. When `holdingsDate` is set, the holdings come from the fund's SEC report for "
                    "that date, which can be months old: say the date. Swaps and futures then count at "
                    "the full value they track, so `coveragePct` can pass 100 and a short is negative. "
                    "When it is null the holdings are undated, and fewer than 10 with `coveragePct` well "
                    "under 100 means the largest position can be missing. Returns all end on `asOf`, in each "
                    "stock's own currency. When the ETF's own price did not load, `asOf` and every "
                    "return are null: retry once. `holdingsStatus` is `top`, `none` (the source lists none, "
                    "as for most bond and gold funds) or `unavailable` (the source gave no answer: "
                    "retry once, except for Korean-listed ETFs, which it never covers)."
                ),
                handler=resolved_service.etf_profile,
                focus_extractor=_focus_from_input_keys("ticker"),
                summary="ETF fee, size and largest holdings with their 1M / 3M returns.",
                http_route_path="/agent/api/etf-profile",
                response_model_name="EtfProfileResponse",
            ),
            TerraFinCapability(
                name="earnings",
                category="fundamentals_valuation",
                description="Fetch earnings history for a ticker.",
                handler=resolved_service.earnings,
                focus_extractor=_focus_from_input_keys("ticker"),
                summary="Earnings history (estimate / reported / surprise) for a ticker.",
                cli_subcommand_name="earnings",
                http_route_path="/agent/api/earnings",
                response_model_name="EarningsResponse",
            ),
            TerraFinCapability(
                name="financials",
                category="fundamentals_valuation",
                description="Fetch a financial statement table for a ticker.",
                handler=resolved_service.financials,
                focus_extractor=_focus_from_input_keys("ticker"),
                backgroundable=True,
                summary="Financial statement table (income / balance / cashflow) for a ticker.",
                cli_subcommand_name="financials",
                http_route_path="/agent/api/financials",
                response_model_name="FinancialStatementResponse",
            ),
            TerraFinCapability(
                name="portfolio",
                category="investor_personas",
                description="Fetch a named guru's 13F book (Buffett/Marks/Druckenmiller). This is NOT the user's holdings.",
                handler=resolved_service.portfolio,
                focus_extractor=_focus_from_input_keys("guru"),
                backgroundable=True,
                summary="Guru 13F book — not the user's holdings.",
                cli_subcommand_name="portfolio",
                http_route_path="/agent/api/portfolio",
                response_model_name="PortfolioResponse",
            ),
            TerraFinCapability(
                name="economic",
                category="market_macro",
                description="Fetch economic indicator series.",
                handler=resolved_service.economic,
                focus_extractor=_economic_focus,
                backgroundable=True,
                summary="Economic indicator series (FRED-backed).",
                cli_subcommand_name="economic",
                http_route_path="/agent/api/economic",
                response_model_name="EconomicResponse",
            ),
            TerraFinCapability(
                name="macro_focus",
                category="market_macro",
                description="Fetch macro summary plus chart-ready series for an instrument.",
                handler=resolved_service.macro_focus,
                focus_extractor=_focus_from_input_keys("name"),
                backgroundable=True,
                summary="Macro summary plus chart-ready series for one instrument.",
                cli_subcommand_name="macro-focus",
                http_route_path="/agent/api/macro-focus",
                response_model_name="MacroFocusResponse",
            ),
            TerraFinCapability(
                name="calendar_events",
                category="market_macro",
                description="Fetch TerraFin calendar events for a month.",
                handler=resolved_service.calendar_events,
                backgroundable=True,
                summary="TerraFin calendar events for a month.",
                cli_subcommand_name="calendar",
                http_route_path="/agent/api/calendar",
                response_model_name="CalendarResponse",
            ),
            # ----- Dashboard widget-parity capabilities -----
            # Each of these mirrors a standalone widget the user sees on the
            # dashboard / market-insights / stock-analysis pages. Without them
            # the user would be surprised the agent can't comment on something
            # they're staring at. Payloads pass through verbatim from the
            # `build_*_payload` / `get_*` route helpers so the two views never
            # diverge (DA audit: High-3/4/5, Med-6).
            TerraFinCapability(
                name="fear_greed",
                category="sentiment_regime",
                description=(
                    "Fetch the CNN Fear & Greed index — same data as the "
                    "`/terminal/api/fear-greed` widget. Returns score, rating, "
                    "previous close, and 1W/1M history."
                ),
                handler=resolved_service.fear_greed,
                summary="CNN Fear & Greed index — score, rating, history.",
                http_route_path="/agent/api/fear-greed",
                response_model_name="FearGreedResponse",
            ),
            TerraFinCapability(
                name="sp500_dcf",
                category="fundamentals_valuation",
                description=(
                    "Fetch the full S&P 500 DCF valuation — same shape as "
                    "`/market-insights/api/dcf/sp500`. Includes scenarios, "
                    "sensitivity matrix, methods, rateCurve, dataQuality."
                ),
                handler=resolved_service.sp500_dcf,
                backgroundable=True,
                summary="Full S&P 500 DCF valuation (scenarios, sensitivity, methods).",
                http_route_path="/agent/api/sp500-dcf",
                response_model_name="DCFValuationResponse",
            ),
            TerraFinCapability(
                name="beta_estimate",
                category="fundamentals_valuation",
                description=(
                    "Fetch a 5-year monthly beta estimate with adjusted beta, "
                    "R², and benchmark — same shape as `/stock/api/beta-estimate`. "
                    "Use this when you need the statistical quality of the beta; "
                    "`company_info` only surfaces a bare beta string."
                ),
                handler=resolved_service.beta_estimate,
                focus_extractor=_focus_from_input_keys("ticker"),
                backgroundable=True,
                summary="5-year monthly beta with adjusted beta, R², benchmark.",
                http_route_path="/agent/api/beta-estimate",
                response_model_name="BetaEstimateResponse",
            ),
            TerraFinCapability(
                name="fcf_history",
                category="fundamentals_valuation",
                description=(
                    "Fetch FCF-per-share history and the three candidate base values "
                    "(3yr_avg, latest_annual, TTM) that the DCF tool's `auto` cascade "
                    "evaluates. Use this when the user asks which FCF figure is being "
                    "used in the valuation or wants to inspect historical FCF trends."
                ),
                handler=resolved_service.fcf_history,
                focus_extractor=_focus_from_input_keys("ticker"),
                backgroundable=True,
                summary="FCF history + 3yr-avg / latest-annual / TTM candidates.",
                http_route_path="/agent/api/fcf-history",
                response_model_name="FcfHistoryResponse",
            ),
            TerraFinCapability(
                name="similarity_search",
                category="screening_patterns",
                description=(
                    "Find stocks whose 1-year price chart most closely resembles the "
                    "target ticker, ranked by normalized shape similarity. "
                    "Searches across `universe` (sp500, kospi200, sp500+kospi200, or "
                    "watchlist). Returns a ranked list of symbols with similarity scores "
                    "in [0, 1] and the number of overlapping trading days. "
                    "Computationally heavy — background when possible."
                ),
                handler=resolved_service.similarity_search,
                focus_extractor=_focus_from_input_keys("ticker"),
                backgroundable=True,
                summary="Chart-pattern similarity search across a stock universe.",
                http_route_path="/agent/api/similarity-search",
                response_model_name="SimilaritySearchResponse",
            ),
            TerraFinCapability(
                name="top_companies",
                category="market_macro",
                description=(
                    "Fetch the market-insights top-companies list — same data as "
                    "`/market-insights/api/top-companies`. Falls back to a yfinance-"
                    "computed market-cap ranking when the private API is unavailable."
                ),
                handler=resolved_service.top_companies,
                summary="Top companies by market cap (private API or yfinance fallback).",
                http_route_path="/agent/api/top-companies",
                response_model_name="TopCompaniesResponse",
            ),
            TerraFinCapability(
                name="sector_strength",
                category="sentiment_regime",
                description=(
                    "Rank the 11 S&P 500 sector ETFs and their sub-sector ETFs (semis, "
                    "banks, gold miners, ...) by volatility-adjusted return, plus KOSPI 200 and "
                    "Korean theme ETFs under `korea` — same data as "
                    "`/market-insights/api/sector-strength`. Each score is the return over "
                    "1W/1M/3M/6M/1Y/3Y/5Y divided by the annualized realized volatility "
                    "over that window; also returns each ETF's 14-day Wilder RSI. A window "
                    "longer than an ETF's history is null. Use for sector rotation and "
                    "relative-strength questions."
                ),
                handler=resolved_service.sector_strength,
                backgroundable=True,
                summary="Sector and sub-sector ETF strength: vol-adjusted returns by window, RSI(14) (public yfinance prices).",
                http_route_path="/agent/api/sector-strength",
                response_model_name="SectorStrengthResponse",
            ),
            TerraFinCapability(
                name="market_regime",
                category="sentiment_regime",
                description=(
                    "Fetch the market regime summary — same data as "
                    "`/market-insights/api/regime`. Returns a short summary, "
                    "confidence, and bulleted signals."
                ),
                handler=resolved_service.market_regime,
                summary="Market regime classification with confidence and signals.",
                http_route_path="/agent/api/market-regime",
                response_model_name="MarketRegimeResponse",
            ),
            TerraFinCapability(
                name="trailing_forward_pe",
                category="sentiment_regime",
                description=(
                    "Fetch the trailing vs. forward P/E spread — same data as "
                    "`/terminal/api/trailing-forward-pe-spread`."
                ),
                handler=resolved_service.trailing_forward_pe,
                backgroundable=True,
                summary="S&P 500 trailing vs forward P/E spread (history + summary).",
                http_route_path="/agent/api/trailing-forward-pe",
                response_model_name="TrailingForwardPeSpreadResponse",
            ),
            TerraFinCapability(
                name="market_breadth",
                category="sentiment_regime",
                description=(
                    "Fetch standalone market-breadth metrics — same data as the "
                    "MarketBreadthCard widget. Was previously bundled inside "
                    "`market_snapshot`; use this capability when the question is "
                    "about whole-market state rather than a single ticker. "
                    "`newHighs` counts S&P 500 members that set a 52-week high: `days` per "
                    "session for the last five, `sectors` over all five by GICS sector "
                    "and sub-industry, with the tickers."
                ),
                handler=resolved_service.market_breadth,
                summary="Market breadth: % advancing and S&P 500 52-week highs (private API).",
                http_route_path="/agent/api/market-breadth",
                response_model_name="MarketBreadthResponse",
            ),
            TerraFinCapability(
                name="watchlist",
                category="portfolio_memory",
                description=(
                    "The user's live watchlist, the source of truth for membership. "
                    "Call this for list-scoped questions: what's moving on my list, "
                    "compare watching vs holding. "
                    "Do not treat watchlist names as holdings."
                ),
                handler=resolved_service.watchlist,
                summary="The user's current watchlist (read-only).",
                http_route_path="/agent/api/watchlist",
                response_model_name="WatchlistResponse",
            ),
            TerraFinCapability(
                name="market_state",
                category="portfolio_memory",
                description=(
                    "Inspect FullMemory MarketState claims (structural/theme/tactical). "
                    "working_memory gives a short summary. Call this "
                    "when you need the full claim set or a specific horizon."
                ),
                handler=resolved_service.market_state,
                summary="FullMemory MarketState inspect.",
                http_route_path="/agent/api/market-state",
                response_model_name="MarketStateMemoryResponse",
            ),
            TerraFinCapability(
                name="working_memory",
                category="portfolio_memory",
                description=(
                    "Read a short memory overview: last-close market claims, a holdings summary, "
                    "the watchlist count, and an optional focus ticker's holding, why-note and research. "
                    "Call it when the question needs the user's memory and you do not know which tool fits. Read-only."
                ),
                handler=resolved_service.working_memory,
                summary="Short memory overview (read-only).",
                http_route_path="/agent/api/working-memory",
                response_model_name="WorkingMemoryResponse",
            ),
            TerraFinCapability(
                name="holdings_snapshot",
                category="portfolio_memory",
                description=(
                    "Inspect FullMemory Holdings: all active position facts "
                    "(symbol, optional cost_basis / size_hint). "
                    "Call when the user asks about their book, portfolio, cost, "
                    "size, or what they own. working_memory is a short summary."
                ),
                handler=resolved_service.holdings_snapshot,
                summary="FullMemory Holdings inspect.",
                http_route_path="/agent/api/holdings-snapshot",
                response_model_name="HoldingsSnapshotResponse",
            ),
            TerraFinCapability(
                name="interests_snapshot",
                category="portfolio_memory",
                description=(
                    "Inspect FullMemory Interests: why-notes plus the live watchlist. "
                    "Watchlist is source of truth for membership. "
                    "Use for list-scoped questions when working_memory only has a count. "
                    "Do not invent a why-note if none was stored."
                ),
                handler=resolved_service.interests_snapshot,
                summary="FullMemory Interests inspect (notes + watchlist).",
                http_route_path="/agent/api/interests-snapshot",
                response_model_name="InterestsSnapshotResponse",
            ),
            TerraFinCapability(
                name="research_notes",
                category="portfolio_memory",
                description=(
                    "Inspect FullMemory research notes: the newest `limit` active pointers "
                    "(default 20, max 100) to past deep-research runs (title, tickers, "
                    "as-of date, task id), newest first; `total` counts every active one. "
                    "Pointers only, with no figures. read_tool_result(task_id=...) reads a report only in "
                    "the session that ran it. Elsewhere fetch live data or run deep_research again."
                ),
                handler=resolved_service.research_notes,
                summary="FullMemory research-note pointers inspect.",
                http_route_path="/agent/api/research-notes",
                response_model_name="ResearchNotesResponse",
            ),
            TerraFinCapability(
                name="memory_get",
                category="portfolio_memory",
                description=(
                    "Inspect memory for one symbol: holding record, interest why-note, "
                    "research-note pointers, and whether it is on the watchlist."
                ),
                handler=resolved_service.memory_get,
                focus_extractor=_focus_from_input_keys("symbol"),
                summary="Per-symbol holdings / interests / research notes inspect.",
                http_route_path="/agent/api/memory-get",
                response_model_name="MemoryGetResponse",
            ),
            TerraFinCapability(
                name="remember_holding",
                category="portfolio_memory",
                description=(
                    "Persist a user-stated holding (symbol, optional "
                    "cost_basis / size_hint). Chat capture records most volunteered "
                    "buys and add-on fills and lists them under [CAPTURED THIS TURN] on that "
                    "turn; when the user states a new holding that is neither listed "
                    "there nor already held, call this before saying it is noted. Also call it "
                    "when the user corrects a field. For an add-on buy of a name already held "
                    "that is not listed there, pass add_on=true with the fill price in cost_basis: "
                    "the fill is recorded and the first cost kept. added_fill null means nothing "
                    "was written. For a held name, cost_basis without add_on replaces the recorded "
                    "cost: use that only when the user corrects it. "
                    "Pass clear_cost=true to erase a wrong cost. Do not write watchlist "
                    "adds as holdings."
                ),
                handler=resolved_service.remember_holding,
                focus_extractor=_focus_from_input_keys("symbol"),
                side_effecting=True,
                summary="Store a holding fact.",
                http_route_path="/agent/api/remember-holding",
                response_model_name="RememberHoldingResponse",
            ),
            TerraFinCapability(
                name="close_holding",
                category="portfolio_memory",
                description=(
                    "Close a user-stated holding (sold / no longer owned). "
                    "Chat capture records most full sales and lists them under [CAPTURED THIS TURN] "
                    "on that turn; when the user says they sold all of a held name that is not "
                    "listed there, call this before saying it is noted. A partial sell or trim "
                    "changes nothing. Also call it when the "
                    "user corrects a capture. Pass forget=true when the user retracts a "
                    "holding they never had or asks to forget it: the row then leaves the "
                    "overview and every snapshot. Not a GDPR erase."
                ),
                handler=resolved_service.close_holding,
                focus_extractor=_focus_from_input_keys("symbol"),
                side_effecting=True,
                summary="Close a holding fact.",
                http_route_path="/agent/api/close-holding",
                response_model_name="CloseHoldingResponse",
            ),
            TerraFinCapability(
                name="remember_interest",
                category="portfolio_memory",
                description=(
                    "Persist why the user watches a symbol (e.g. 'AI capex proxy'), replacing "
                    "its earlier why-note. Chat capture never writes why-notes, so call this "
                    "when the user says why they watch or follow a name, even in passing. "
                    "The symbol must be on the watchlist, which remains the source of truth "
                    "for membership. If it is not, nothing is saved: tell the user the name must "
                    "be on the watchlist first."
                ),
                handler=resolved_service.remember_interest,
                focus_extractor=_focus_from_input_keys("symbol"),
                side_effecting=True,
                summary="Store an interest why-note.",
                http_route_path="/agent/api/remember-interest",
                response_model_name="RememberInterestResponse",
            ),
            TerraFinCapability(
                name="forget_interest",
                category="portfolio_memory",
                description=(
                    "Forget a symbol's why-note when the user says the reason no longer "
                    "holds or asks to forget it. The note leaves the overview and every "
                    "snapshot. It does not change the watchlist."
                ),
                handler=resolved_service.forget_interest,
                focus_extractor=_focus_from_input_keys("symbol"),
                side_effecting=True,
                summary="Forget an interest why-note.",
                http_route_path="/agent/api/forget-interest",
                response_model_name="ForgetInterestResponse",
            ),
            TerraFinCapability(
                name="retire_market_claim",
                category="portfolio_memory",
                description=(
                    "Retire a stored MarketState claim (horizon, key as market_state lists them) "
                    "when the user says it is wrong or out of date. Nothing replaces it: a new "
                    "claim comes only from the newsletter. Claims past their expiry age retire "
                    "on their own."
                ),
                handler=resolved_service.retire_market_claim,
                side_effecting=True,
                summary="Retire a MarketState claim.",
                http_route_path="/agent/api/retire-market-claim",
                response_model_name="RetireMarketClaimResponse",
            ),
            TerraFinCapability(
                name="put_market_state",
                category="portfolio_memory",
                description=(
                    "Write or supersede a semantic MarketState claim "
                    "(horizon=structural|theme|tactical, key, claim). "
                    "Do not store live prices, yields, Fear & Greed scores, or other live data — "
                    "re-fetch those with tools. Writes source 'manual' only."
                ),
                handler=resolved_service.put_market_state,
                side_effecting=True,
                summary="Write a MarketState claim.",
                http_route_path="/agent/api/put-market-state",
                response_model_name="PutMarketStateResponse",
            ),
            TerraFinCapability(
                name="open_chart",
                category="charts_session",
                description="Create or update a TerraFin chart session and return a chart artifact.",
                handler=resolved_chart_opener,
                focus_extractor=_chart_focus,
                artifact_builder=_chart_artifact,
                side_effecting=True,
                summary="Create or update a chart session bound to the conversation.",
                cli_subcommand_name="open-chart",
                # Hosted-only: no parity HTTP route. Chart artifacts are bound
                # to the active session.
                http_route_path=None,
                response_model_name="ChartOpenResponse",
            ),
            TerraFinCapability(
                name="fundamental_screen",
                category="fundamentals_valuation",
                description="Run fundamental quality and moat screening for a ticker (ROE, margins, earnings quality, balance sheet, pricing power).",
                handler=resolved_service.fundamental_screen,
                focus_extractor=_focus_from_input_keys("ticker"),
                backgroundable=True,
                summary="Fundamental quality and moat screen for a ticker.",
                http_route_path="/agent/api/fundamental-screen",
                response_model_name="FundamentalScreenResponse",
            ),
            TerraFinCapability(
                name="growth_series",
                category="fundamentals_valuation",
                description="Fetch revenue and EPS values with their year-over-year change, from the annual and quarterly income statements.",
                handler=resolved_service.growth_series,
                focus_extractor=_focus_from_input_keys("ticker"),
                backgroundable=True,
                summary="Revenue and EPS YoY growth series for a ticker.",
                cli_subcommand_name="growth-series",
                http_route_path="/agent/api/growth-series",
                response_model_name="GrowthSeriesResponse",
            ),
            TerraFinCapability(
                name="risk_profile",
                category="sentiment_regime",
                description="Compute statistical risk profile for an asset (tail risk, convexity, volatility regime, drawdown).",
                handler=resolved_service.risk_profile,
                focus_extractor=_focus_from_input_keys("name"),
                backgroundable=True,
                summary="Statistical risk profile (tail risk, convexity, vol regime, drawdown).",
                http_route_path="/agent/api/risk-profile",
                response_model_name="RiskProfileResponse",
            ),
            TerraFinCapability(
                name="valuation",
                category="fundamentals_valuation",
                description=(
                    "Run DCF, reverse DCF, relative valuation, and Graham Number for a ticker. "
                    "Optional inputs let the agent mirror the frontend's DCF input form: "
                    "`projection_years` (5/10/15) sets the explicit forecast horizon; "
                    "`fcf_base_source` (`auto`/`3yr_avg`/`ttm`/`latest_annual`) picks the base "
                    "FCF/share — `auto` cascades 3yr_avg → annual → ttm and is the default. "
                    "Supplying ALL three of `breakeven_year`, `breakeven_cash_flow_per_share`, "
                    "and `post_breakeven_growth_pct` switches to turnaround mode: pre-breakeven "
                    "years interpolate linearly from the (possibly negative) current FCF to the "
                    "breakeven value; post-breakeven years compound at the given rate fading "
                    "toward terminal growth. Use turnaround mode when the user is valuing a "
                    "company with current negative FCF whose thesis is a future turn."
                ),
                handler=resolved_service.valuation,
                focus_extractor=_focus_from_input_keys("ticker"),
                backgroundable=True,
                summary="DCF (incl. turnaround mode), reverse DCF, relative valuation, Graham number.",
                http_route_path="/agent/api/valuation",
                response_model_name="ValuationResponse",
            ),
            TerraFinCapability(
                name="sec_filings",
                category="filings_research",
                description=(
                    "List recent 10-K / 10-Q / 8-K filings and registration statements (S-1, F-1, "
                    "their amendments, and 424B1 / 424B4 prospectuses) with SEC EDGAR links. `ticker` takes a "
                    "ticker, a CIK written `CIK<digits>`, or a company name; a company that has filed to "
                    "list but has no ticker yet is found by name, and `matchedCompany` names the filer "
                    "found. Pass the returned `ticker` (then `CIK<digits>`) to `sec_filing_document` "
                    "and `sec_filing_section`. "
                    "Call this ONCE when you need to pivot to a filing not currently in view. The "
                    "response's `latestByForm` dict is the direct lookup: "
                    "`latestByForm['10-K'].accession` / `.primaryDocument` give you everything "
                    "`sec_filing_section` needs. Do NOT scan the flat `filings` array — it's "
                    "chronological, so 8-Ks cluster at the top and the 10-K/10-Q you want may be in "
                    "position 5+.\n"
                    "If a filing is already shown in the user's view context, DON'T call this tool at "
                    "all — the accession and primaryDocument live in `current_view_context.selection`.\n"
                    "OUTPUT FORMAT — pick by question type:\n"
                    "• Quantitative filing analysis ('analyze the 10-Q', 'what do the numbers say'): "
                    "(1) lead with a '## TL;DR' of 3-5 bullets where each bullet is a punchline number "
                    "or concrete insight — no filler adjectives; "
                    "(2) follow with a compact '## Key numbers' table (≤6 rows) comparing current vs "
                    "prior-year period, showing only metrics that move the thesis; tables MUST include "
                    "the `| --- |` header-separator row after the header row; "
                    "(3) narrate with named subsections ('### The X story', '### The Y anomaly') of "
                    "≤3 sentences each, **bolding** one driver number per sentence maximum; "
                    "(4) close with '## Not disclosed in this filing' as a short bulleted list.\n"
                    "• Qualitative/descriptive question ('what is their business', 'how do they make "
                    "money', 'what are the risks'): 2-4 short paragraphs grounded in the full section "
                    "body (you MUST have called sec_filing_section first — don't answer off the 4 KB "
                    "excerpt). Lead with the single most important sentence, then add specifics: "
                    "products/segments, go-to-market, differentiation, any concrete numbers the "
                    "filing discloses. Skip the TL;DR bullets and Key-numbers table — they're for "
                    "quantitative questions, not descriptive ones.\n"
                    "EDITORIAL DISCIPLINE (strict — reviewers will reject otherwise): "
                    "(a) no adjectives not grounded in the filing text — avoid 'notable', 'heavy lifting', "
                    "'nearly wiped', 'pristine'; if you flip management's spin, cite the arithmetic that "
                    "supports the flip (and report the net number management disclosed); "
                    "(b) numbers in the TL;DR MUST match the Key-numbers table exactly — no '+12%' in one "
                    "and '+11.6%' in the other for the same metric; "
                    "(c) when the fixture provides both QoQ and YoY deltas (or both Q and YTD), report "
                    "both — a QoQ drop can hide YoY expansion and vice versa; "
                    "(d) scan every statement for line items moving >50% YoY and surface them — a "
                    "13x jump in a small bucket or a credits line halving is exactly what skimmers want; "
                    "(e) if MD&A rounding or direction contradicts what you compute from the statements, "
                    "report BOTH and prefer the statement-derived number, flagging the discrepancy."
                ),
                handler=resolved_service.sec_filings,
                focus_extractor=_focus_from_input_keys("ticker"),
                summary="List recent 10-K / 10-Q / 8-K filings and registration statements with EDGAR URLs.",
                http_route_path="/agent/api/sec-filings",
                response_model_name="SecFilingsListResponse",
            ),
            TerraFinCapability(
                name="sec_filing_document",
                category="filings_research",
                description=(
                    "Fetch the table of contents (section titles, slugs, and sizes) for a specific "
                    "10-K, 10-Q, S-1, or other SEC filing. Returns structure only — use `sec_filing_section` "
                    "to pull the actual prose. Requires the accession and primaryDocument fields from "
                    "`sec_filings` or the current view context. Pass the filing's `form`: a registration "
                    "statement or prospectus is split by its own index only when `form` names it.\n"
                    "Analyst discovery protocol — do NOT assume fixed item numbers across different "
                    "forms. Instead, scan the TOC for titles containing these keywords:\n"
                    "• Financial Data: 'Financial Statements', 'Notes', 'Consolidated Statements'.\n"
                    "• Strategy & Operations: 'Business', 'Management's Discussion', 'MD&A'.\n"
                    "• Risk & Legal: 'Risk Factors', 'Legal Proceedings', 'Controls'.\n"
                    "Plan to fetch the specific sections that contain the evidence needed for your "
                    "answer rather than guessing from summaries."
                ),
                handler=resolved_service.sec_filing_document,
                focus_extractor=_focus_from_input_keys("ticker"),
                backgroundable=True,
                summary="Filing table-of-contents (sections + char counts) without full body.",
                http_route_path="/agent/api/sec-filing-document",
                response_model_name="SecFilingDocumentResponse",
            ),
            TerraFinCapability(
                name="sec_filing_section",
                category="filings_research",
                description=(
                    "Fetch the verbatim markdown body of a single filing section by slug. "
                    "The slug MUST come verbatim from a prior `sec_filing_document` call's TOC — "
                    "NEVER guess slug names from SEC filing conventions (the parser does not always "
                    "match convention; trust the actual TOC, not your prior knowledge).\n"
                    "\n"
                    "REQUIRED WORKFLOW (follow in order):\n"
                    "1. Call `sec_filing_document(ticker, accession, primaryDocument, form)` first to "
                    "obtain the TOC. Every entry has `{slug, text, charCount}`.\n"
                    "2. Pick the slug whose `text` matches what the user is asking about. If no text "
                    "matches cleanly (e.g. user asked about 'earnings' but there is no Item labelled "
                    "'Financial Statements'), use `charCount` as a size signal — the LARGEST section "
                    "in the relevant Part usually contains the content. 10-K MD&A and Financial "
                    "Statements often appear as a single very large section when the parser misses the "
                    "Item 7 / Item 8 split; a 200 KB section body in Part II is almost certainly "
                    "financial reporting regardless of what its heading says.\n"
                    "3. Pass that exact slug string to this tool. Do not reformat it, translate it, or "
                    "guess a canonical form.\n"
                    "\n"
                    "IF THIS TOOL RETURNS 'section not found': do NOT tell the user the section "
                    "doesn't exist. The error response includes the full list of available slugs with "
                    "their sizes. Pick one from that list (prefer the largest one in the relevant Part "
                    "if no name matches), and retry this tool immediately. Only after a second real "
                    "failure should you report inability to find the content.\n"
                    "\n"
                    "OUTPUT PROPERTIES:\n"
                    "- Returns raw, un-truncated markdown including tables. Use the tables to "
                    "recompute margins, growth rates, and capital allocation signals directly from "
                    "source data — do not fall back to the `financials` summary tool.\n"
                    "- If the user is viewing a filing, the `sectionExcerpt` in their view-context is "
                    "only ~4 KB. Substantive questions (strategy, full financials, segment detail) "
                    "REQUIRE this tool to fetch the full section body (often 100 KB+).\n"
                    "\n"
                    "VERBATIM CITATION RULE:\n"
                    "When you quote risk factors, MD&A language, forward-looking statements, or "
                    "legal commitments from the returned body, copy the exact wording inside "
                    "quotation marks and name the section. Do NOT paraphrase — users need to be "
                    "able to verify what the filing actually says, not what you think it says. "
                    "Paraphrasing into friendlier English in safety-sensitive sections is a bug."
                ),
                handler=resolved_service.sec_filing_section,
                focus_extractor=_focus_from_input_keys("ticker"),
                backgroundable=True,
                summary="Verbatim markdown body of one filing section by slug.",
                http_route_path="/agent/api/sec-filing-section",
                response_model_name="SecFilingSectionResponse",
            ),
            TerraFinCapability(
                name="dart_filings",
                category="filings_research",
                description=(
                    "List a Korean company's DART filings from OpenDART, newest first, with "
                    "`rcept_no`, `report_nm`, `rcept_dt` and a DART viewer `url`. `ticker` takes a "
                    "6-digit KRX stock code (005930 or 005930.KS) or an 8-digit DART corp code. "
                    "`kind` defaults to 'A' (periodic reports: 사업보고서 annual, 반기보고서 half, "
                    "분기보고서 quarterly). The range defaults to the last year; pass start_date / "
                    "end_date (YYYY-MM-DD) for another. `latestByReport['분기보고서']` gives the newest "
                    "filing of each report type. Pass its `rcept_no` to `dart_filing_document` and "
                    "`dart_filing_section`. Needs the OPENDART_API key."
                ),
                handler=resolved_service.dart_filings,
                focus_extractor=_focus_from_input_keys("ticker"),
                summary="List a Korean company's DART filings (periodic reports by default) with viewer links.",
                http_route_path="/agent/api/dart-filings",
                response_model_name="DartFilingsListResponse",
            ),
            TerraFinCapability(
                name="dart_filing_document",
                category="filings_research",
                description=(
                    "Fetch the table of contents (section titles, slugs, levels and sizes) of a DART "
                    "report by `rcept_no`, without the body. Titles come from the report's own "
                    "structure, in Korean (e.g. 'II. 사업의 내용', '2-1. 연결 재무상태표', notes such as "
                    "'27. 부문별 보고 (연결)'). Then read a section with `dart_filing_section`."
                ),
                handler=resolved_service.dart_filing_document,
                focus_extractor=_focus_from_input_keys("ticker"),
                backgroundable=True,
                summary="DART report table of contents (sections + char counts) without the body.",
                http_route_path="/agent/api/dart-filing-document",
                response_model_name="DartFilingDocumentResponse",
            ),
            TerraFinCapability(
                name="dart_filing_section",
                category="filings_research",
                description=(
                    "Fetch the markdown body of one DART report section, sub-sections included. "
                    "`section` takes a title or slug from `dart_filing_document`'s TOC; spacing and "
                    "case are ignored, and a unique partial title also matches. A miss raises an error "
                    "listing every title, so retry with one of them. Tables keep the filing's own "
                    "units (often 백만원, millions of won). Quote the text verbatim when citing it."
                ),
                handler=resolved_service.dart_filing_section,
                focus_extractor=_focus_from_input_keys("ticker"),
                backgroundable=True,
                summary="Markdown body of one DART report section by title or slug.",
                http_route_path="/agent/api/dart-filing-section",
                response_model_name="DartFilingSectionResponse",
            ),
            TerraFinCapability(
                name="dart_financial_statements",
                category="filings_research",
                description=(
                    "Fetch a Korean company's XBRL financial statements from OpenDART "
                    "(fnlttSinglAcntAll): one row per account with `sj_div` (BS, IS, CIS, CF, SCE), "
                    "`account_id`, `account_nm`, `thstrm_amount` (this period; for a quarter, the "
                    "3-month amount on IS/CIS), `thstrm_add_amount` (year to date), and prior-period "
                    "columns. Amounts are integers in won (KRW), not millions. Values are raw XBRL "
                    "as filed: a payment such as dividends paid or capex is a positive number on CF, "
                    "so read the sign from the account, not the value. `report` is annual, half, q1 "
                    "or q3; `fs_div` is CFS (consolidated) or OFS (separate)."
                ),
                handler=resolved_service.dart_financial_statements,
                focus_extractor=_focus_from_input_keys("ticker"),
                summary="XBRL statement rows from OpenDART, amounts in won as filed.",
                http_route_path="/agent/api/dart-financial-statements",
                response_model_name="DartFinancialStatementsResponse",
            ),
            TerraFinCapability(
                name="filed_statements",
                category="filings_research",
                description=(
                    "One quarter's consolidated income, balance and cash flow statements exactly as the company "
                    "filed them: a US ticker reads its 10-Q from SEC EDGAR, a 6-digit KRX code its DART report "
                    "(needs OPENDART_API). Each line has the printed `label`, its XBRL `concept` (null when none), "
                    "`value`, `total` (a subtotal or total line) and `unit` ('per_share' or 'shares'; absent for "
                    "money). Money is in millions of `currency`; EPS is as printed. Income is the three-month "
                    "column and balance the period end. Cash flow is the quarter alone: this filing's year to date "
                    "less the previous filing's, line by line; a line only the previous filing had is marked "
                    "`previous_only` and `unmatched_prior` lists lines with no prior match. `period_end` is the "
                    "filing's period end (sec_filings' reportDate); a 10-K or fourth quarter raises."
                ),
                handler=resolved_service.filed_statements,
                focus_extractor=_focus_from_input_keys("ticker"),
                backgroundable=True,
                summary="One quarter's consolidated statements as filed (SEC 10-Q or DART report), money in millions.",
                http_route_path="/agent/api/filed-statements",
                response_model_name="FiledStatementsResponse",
            ),
            TerraFinCapability(
                name="deep_research",
                category="filings_research",
                description=(
                    "Research a question in depth and write a cited report. A research agent searches "
                    "the web, reads pages, filings and any `documents` the user supplied, calls "
                    "TerraFin's data tools, calculates figures, and decides when it has enough; "
                    "a reviewer checks the report before it returns. Pass the user's question as asked. "
                    "It takes minutes. ASK FIRST: unless the user asked for deep research or a report by "
                    "name, call `ask_user` with options such as 'Run deep research (a few minutes)' and "
                    "'Quick answer now', in the user's language, and start it only after the user picks "
                    "deep research. Not for a single lookup such as a price or a filing section."
                ),
                handler=build_deep_research_handler(resolved_service, lambda: registry.list()),
                backgroundable=True,
                background_only=True,
                summary="Agent-run deep research: searches, reads, computes, and writes a cited report.",
                # Hosted-only: no parity HTTP route. Runs as a background task
                # bound to the active session.
                http_route_path=None,
                response_model_name="DeepResearchReportResponse",
            ),
        ]
    )
    return registry
