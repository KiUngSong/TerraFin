import logging
import math
import re
from typing import Any, Iterable

from fastapi import HTTPException

from TerraFin.agent.memory import (
    AgentMemoryDisabledError,
    AgentMemoryService,
    agent_memory_enabled,
    get_agent_memory_service,
)
from TerraFin.agent.memory.contracts import MARKET_HORIZONS, watchlist_symbols
from TerraFin.analytics.analysis.fundamental.dcf import (
    build_stock_dcf_payload,
    build_stock_reverse_dcf_payload,
)
from TerraFin.analytics.analysis.fundamental.dcf.presenters import build_sp500_dcf_payload
from TerraFin.analytics.analysis.fundamental.growth import build_growth_series
from TerraFin.analytics.analysis.fundamental.screen import run_fundamental_screen
from TerraFin.analytics.analysis.risk.profile import run_risk_profile
from TerraFin.analytics.analysis.risk.returns import extract_close_series
from TerraFin.data import DataFactory, find_company, get_data_factory, indicator_registry
from TerraFin.data.contracts import TimeSeriesDataFrame
from TerraFin.data.providers.corporate.filings import dart
from TerraFin.data.providers.corporate.filings.filed import get_filed_statements
from TerraFin.data.watchlist_service import get_watchlist_service
from TerraFin.interface.pages.market_insights.payloads import (
    build_macro_info_payload,
    canonical_macro_name,
    get_macro_description,
    resolve_macro_type,
)
from TerraFin.interface.pages.stock.data_routes import build_beta_estimate_payload
from TerraFin.interface.pages.stock.payloads import (
    build_company_info_payload,
    build_earnings_payload,
    build_etf_profile_payload,
    build_filing_document_payload,
    build_filings_list_payload,
    build_financial_statement_payload,
    resolve_ticker_query,
)

from ._formatters import (
    DEFAULT_RECENT_PERIOD,
    _calendar_processing,
    _chunk_processing,
    _compute_indicator_results,
    _full_processing,
    _normalize_depth,
    _normalize_view,
    _price_action,
    _primary_series,
    _series_closes,
    _series_points,
)


_logger = logging.getLogger(__name__)


# Indicators served by `market_snapshot` whose underlying fetch path honors
# `force_refresh` (i.e. threads through to CacheManager.get_payload). Anything
# else routed through `_market_series` ignores the kwarg today — composite
# indicators like Vol Regime/VVIX-VIX Ratio/Fear & Greed/CAPE/SPX GEX/Net
# Breadth go through MarketIndicator.get_recent_history wrappers that don't
# take the kwarg, so force_refresh is silently a no-op for those. We log an
# INFO line when that happens so callers aren't surprised.
_FORCE_REFRESH_INDIRECT_MARKET_INDICATORS = frozenset(
    {
        "Vol Regime",
        "VVIX/VIX Ratio",
        "Fear & Greed",
        "Net Breadth",
        "52-Week Highs",
        "CAPE",
        "Trailing-Forward P/E Spread",
        "SPX GEX",
    }
)


class TerraFinAgentService:
    def __init__(self, data_factory: DataFactory | None = None) -> None:
        self._data_factory = data_factory or get_data_factory()

    def _market_series(
        self,
        name: str,
        *,
        depth: str = "auto",
        view: str = "daily",
        force_refresh: bool = False,
    ) -> dict[str, Any]:
        requested_depth = _normalize_depth(depth)
        resolved_view = _normalize_view(view)
        display_name = name.strip()
        if not display_name:
            raise ValueError("Name is required")
        canonical_name = canonical_macro_name(display_name)
        if resolve_macro_type(canonical_name) is not None:
            display_name = canonical_name

        if force_refresh and display_name in _FORCE_REFRESH_INDIRECT_MARKET_INDICATORS:
            # Composite/private indicators short-circuit through their own
            # MarketIndicator.get_recent_history wrappers, which don't
            # currently thread the kwarg down to CacheManager.get_payload.
            # Log so callers aren't surprised that force_refresh is a no-op
            # here. See `_FORCE_REFRESH_INDIRECT_MARKET_INDICATORS` for the
            # set. A registry-wide refactor would let these honor the kwarg
            # — tracked separately.
            _logger.info(
                "market_snapshot: force_refresh=True is a no-op for indicator '%s' "
                "(composite/private path does not thread the kwarg through)",
                display_name,
            )

        if requested_depth == "full":
            frame = self._data_factory.get(display_name)
            if frame is None or frame.empty:
                raise LookupError(f"No data found for '{display_name}'")
            frame.name = display_name
            series = _primary_series(frame, view=resolved_view)
            processing = _full_processing(
                requested_depth=requested_depth,
                source_version="datafactory-full",
                view=resolved_view,
                frame=frame,
            )
            return {"name": display_name, "series": series, "processing": processing, "frame": frame}

        history_chunk = self._data_factory.get_recent_history(
            display_name, period=DEFAULT_RECENT_PERIOD, force_refresh=force_refresh
        )
        if history_chunk.frame is None or history_chunk.frame.empty:
            raise LookupError(f"No data found for '{display_name}'")
        history_chunk.frame.name = display_name
        series = _primary_series(history_chunk.frame, view=resolved_view)
        processing = _chunk_processing(
            requested_depth=requested_depth,
            view=resolved_view,
            history_chunk=history_chunk,
        )
        return {"name": display_name, "series": series, "processing": processing, "frame": history_chunk.frame}

    def resolve(self, query: str) -> dict[str, Any]:
        payload = resolve_ticker_query(query)
        payload["processing"] = _full_processing(
            requested_depth="full",
            source_version="resolver",
            view=None,
            frame=None,
        )
        return payload

    def indicator_search(self, query: str, *, limit: int = 10) -> dict[str, Any]:
        """Find indicators by substring, over both symbol and description.

        The step before every series call: `resolve` only matches a name you
        already know exactly and answers an unknown string with a stock guess,
        so this is what turns "the 10-year yield" into `Treasury-10Y`. Feed a
        match's `symbol` to `market_data`.
        """
        from TerraFin.data.factory import DataFactory

        matches = DataFactory().search_indicators(query, limit=limit)
        return {
            "query": query,
            "count": len(matches),
            "matches": [{"symbol": m.symbol, "name": m.name, "group": m.group} for m in matches],
            "processing": _full_processing(
                requested_depth="full",
                source_version="indicator-catalog",
                view=None,
                frame=None,
            ),
        }

    def market_data(self, name: str, *, depth: str = "auto", view: str = "daily") -> dict[str, Any]:
        payload = self._market_series(name, depth=depth, view=view)
        series = payload["series"]
        return {
            "ticker": payload["name"],
            "seriesType": series.get("seriesType", "line"),
            "count": len(series.get("data", [])),
            "data": _series_points(series),
            "processing": payload["processing"],
        }

    def indicators(
        self, name: str, indicators: str | Iterable[str], *, depth: str = "auto", view: str = "daily"
    ) -> dict[str, Any]:
        payload = self._market_series(name, depth=depth, view=view)
        requested = (
            [item.strip() for item in indicators.split(",") if item.strip()]
            if isinstance(indicators, str)
            else [str(item).strip() for item in indicators if str(item).strip()]
        )
        results, unknown = _compute_indicator_results(payload["series"], requested)
        return {
            "ticker": payload["name"],
            "indicators": results,
            "unknown": unknown,
            "processing": payload["processing"],
        }

    def patterns(self, name: str, *, depth: str = "auto", view: str = "daily") -> dict[str, Any]:
        """Evaluate every named market pattern against the latest bar."""
        from TerraFin.analytics.analysis.patterns import evaluate as _eval_patterns

        payload = self._market_series(name, depth=depth, view=view)
        frame = payload["frame"]
        ticker = payload["name"]
        signals = _eval_patterns(ticker, frame)
        return {
            "ticker": ticker,
            "signals": [
                {
                    "name": s.name,
                    "severity": s.severity,
                    "message": s.message,
                    "snapshot": s.snapshot,
                }
                for s in signals
            ],
            "total": len(signals),
            "processing": payload["processing"],
        }

    def pattern_scan(
        self,
        *,
        group: str | None = None,
        tickers: str | list[str] | None = None,
        severity_min: str = "low",
        limit: int = 200,
    ) -> dict[str, Any]:
        """Sweep a symbol set for pattern triggers instead of checking one ticker."""
        from TerraFin.analytics.reports.scanner import scan_detailed

        order = {"low": 0, "medium": 1, "high": 2}
        if severity_min not in order:
            raise ValueError(f"severity_min must be one of {sorted(order)}, got {severity_min!r}")

        # Resolve the symbol set here rather than letting the scanner read the
        # watchlist, so `scanned` reports true coverage instead of only the
        # symbols that happened to trigger.
        if tickers is None:
            snapshot = get_watchlist_service().get_watchlist_snapshot(group=group) or []
            symbols = [str(item["symbol"]).upper() for item in snapshot]
        elif isinstance(tickers, str):
            symbols = [item.strip().upper() for item in tickers.split(",") if item.strip()]
        else:
            symbols = [str(item).strip().upper() for item in tickers if str(item).strip()]

        # 3y matches the window the single-ticker `patterns` capability uses, so
        # the two agree; the scanner's own 1y default cannot reach the patterns
        # that need more history.
        signals, failed = scan_detailed(tickers=symbols, period="3y") if symbols else ([], [])
        threshold = order[severity_min]
        matched = [s for s in signals if order.get(s.severity, 0) >= threshold]

        total_matched = len(matched)
        truncated = total_matched > limit
        shown = matched[:limit] if truncated else matched

        warnings: list[str] = []
        if failed:
            preview = ", ".join(failed[:5])
            more = "" if len(failed) <= 5 else f" (+{len(failed) - 5} more)"
            warnings.append(f"{len(failed)} symbol(s) could not be scanned: {preview}{more}")
        if truncated:
            warnings.append(f"signal list truncated to limit={limit}; raise severity_min to narrow instead")

        return {
            "group": group,
            "severityMin": severity_min,
            "requested": len(symbols),
            "scanned": len(symbols) - len(failed),
            "failed": len(failed),
            "truncated": truncated,
            "warnings": warnings,
            "matched": total_matched,
            "returned": len(shown),
            "signals": [
                {
                    "name": s.name,
                    "ticker": s.ticker,
                    "severity": s.severity,
                    "message": s.message,
                    "snapshot": s.snapshot,
                }
                for s in shown
            ],
            "processing": _full_processing(
                requested_depth="full",
                source_version="pattern-scan",
                view=None,
                frame=None,
            ),
        }

    def news(
        self,
        ticker: str | None = None,
        *,
        query: str | None = None,
        days: int = 7,
        limit: int = 25,
    ) -> dict[str, Any]:
        """Recent headlines for a ticker or free-form query."""
        resolved = (query or ticker or "").strip()
        if not resolved:
            raise ValueError("Either ticker or query is required")

        feed = self._data_factory.get_news(resolved, days=days, limit=limit)
        return {
            "query": feed.query,
            "days": feed.days,
            "fetchedAt": feed.fetched_at,
            "count": len(feed.items),
            "items": [
                {
                    "title": item.title,
                    "headline": item.headline,
                    "publishedAt": item.published_at,
                    "source": item.source,
                    "sourceUrl": item.source_url,
                    "url": item.url,
                }
                for item in feed.items
            ],
            "warnings": feed.warnings,
            "processing": _full_processing(
                requested_depth="full",
                source_version="news-google-rss",
                view=None,
                frame=None,
            ),
        }

    def consensus(self, ticker: str) -> dict[str, Any]:
        """Forward consensus estimates, revisions, and price targets."""
        estimates = self._data_factory.get_consensus_estimates(ticker)

        def _period_rows(periods) -> list[dict[str, Any]]:
            return [
                {
                    "period": item.period,
                    "avg": item.avg,
                    "low": item.low,
                    "high": item.high,
                    "analystCount": item.analyst_count,
                    "growth": item.growth,
                    "yearAgo": item.year_ago,
                    "dispersion": item.dispersion,
                }
                for item in periods
            ]

        warnings = list(estimates.warnings)
        if estimates.cache_tier and estimates.cache_tier != "fresh":
            warnings.append(f"served from cache tier: {estimates.cache_tier}")

        # Two distinguishable reasons for an empty payload, plus a fallback. An
        # all-empty upstream response is NOT one of them: it is genuinely
        # ambiguous, so it arrives as `upstream_failed` and is described as such
        # rather than being asserted either way.
        if not estimates.has_coverage:
            if estimates.upstream_failed:
                hint = (
                    f" The instrument type looks like {estimates.quote_type_hint}, which is a hint only —"
                    " it is recovered from endpoints that stay up when the estimate endpoint is down."
                    if estimates.quote_type_hint
                    else ""
                )
                warnings.append(
                    "no estimate data was returned at all. That is either a symbol without analyst "
                    "estimates (normal for indices and ETFs) or an upstream failure — upstream "
                    "reports both as an empty result, so this is evidence of neither." + hint
                )
            elif estimates.estimates_missing:
                warnings.append(
                    "other surfaces responded but every estimate surface was empty. That is either a "
                    "symbol without analyst coverage or a partial upstream failure — treat it as "
                    "evidence of neither"
                )
            else:
                warnings.append(
                    "no forward estimates are present; the reason could not be determined, so "
                    "treat this as unavailable rather than as absent coverage"
                )

        return {
            "ticker": estimates.ticker,
            "asOf": estimates.as_of,
            "currency": estimates.currency,
            "hasCoverage": estimates.has_coverage,
            "upstreamFailed": estimates.upstream_failed,
            "estimatesMissing": estimates.estimates_missing,
            "quoteTypeHint": estimates.quote_type_hint,
            "cacheTier": estimates.cache_tier,
            "epsEstimates": _period_rows(estimates.eps),
            "revenueEstimates": _period_rows(estimates.revenue),
            "revisions": [
                {
                    "period": item.period,
                    "up7d": item.up_7d,
                    "down7d": item.down_7d,
                    "up30d": item.up_30d,
                    "down30d": item.down_30d,
                    "net30d": item.net_30d,
                    "direction30d": item.direction_30d,
                }
                for item in estimates.revisions
            ],
            "priceTargets": {
                "current": estimates.price_targets.current,
                "mean": estimates.price_targets.mean,
                "median": estimates.price_targets.median,
                "low": estimates.price_targets.low,
                "high": estimates.price_targets.high,
                "upsideToMeanPct": estimates.price_targets.upside_to_mean_pct,
            },
            "recommendations": [dict(row) for row in estimates.recommendations],
            "warnings": warnings,
            "processing": _full_processing(
                requested_depth="full",
                source_version="consensus-estimates",
                view=None,
                frame=None,
            ),
        }

    def market_snapshot(
        self,
        name: str,
        *,
        depth: str = "auto",
        view: str = "daily",
        force_refresh: bool = False,
    ) -> dict[str, Any]:
        """Per-ticker price action + indicators only.

        Previously bundled market-wide `market_breadth` and `watchlist`
        inside this response, which mixed a per-ticker view with
        whole-market state — the agent would reference breadth numbers
        alongside a ticker snapshot and risk diverging from the
        standalone MarketBreadthCard widget if the widget refreshed on
        its own. Use the `market_breadth` and `watchlist` capabilities
        for those (matching the standalone widgets).

        ``force_refresh=True`` skips the 24h yfinance.full cache READ for
        the resolved ticker and re-fetches from upstream. The on-disk
        artifact is preserved on fetch failure so the next non-force
        caller still sees the prior bar (no stale-loss-on-failure).
        Single-flight in the cache manager coalesces concurrent
        force_refresh callers so two simultaneous requests don't fan
        out to upstream. Use sparingly — only for time-sensitive
        snapshots where the TTL may be hiding a freshly-closed bar.
        Default ``False`` keeps the cache hot to avoid hammering
        upstream. NOTE: composite/private indicators (Vol Regime,
        VVIX/VIX Ratio, Fear & Greed, Net Breadth, 52-Week Highs, CAPE,
        Trailing-Forward P/E Spread, SPX GEX) ignore ``force_refresh``
        today; an INFO log is emitted when it's set for one of those.
        """
        payload = self._market_series(name, depth=depth, view=view, force_refresh=force_refresh)
        series = payload["series"]
        indicator_results, _ = _compute_indicator_results(series, ["rsi", "macd", "bb"])
        processing = payload["processing"]
        return {
            "ticker": payload["name"],
            "price_action": _price_action(series),
            "indicators": {
                "rsi": indicator_results.get("rsi", {}).get("values", {}).get("value"),
                "macd_signal": indicator_results.get("macd", {}).get("values", {}).get("signal"),
                "bb_position": indicator_results.get("bb", {}).get("values", {}).get("position"),
            },
            "asof": processing.get("loadedEnd"),
            "processing": processing,
        }

    def lppl_analysis(self, name: str, *, depth: str = "auto", view: str = "daily") -> dict[str, Any]:
        from TerraFin.analytics.analysis.technical.lppl import lppl

        payload = self._market_series(name, depth=depth, view=view)
        closes = _series_closes(payload["series"])
        result = lppl(closes)

        pct = result.confidence * 100
        if pct < 5:
            interpretation, market_state = "No LPPL pattern", "Normal market"
        elif pct < 15:
            interpretation, market_state = "Some bubble possibility", "Caution warranted"
        elif pct < 25:
            interpretation, market_state = "Growing bubble formation", "Warning level"
        elif pct < 40:
            interpretation, market_state = "High confidence", "Overheated (crash likely)"
        else:
            interpretation, market_state = "Very high confidence", "Bubble peak, crash imminent"

        fits = [
            {
                "tc": f.tc,
                "m": f.m,
                "omega": f.omega,
                "b": f.b,
                "c_over_b": f.c / abs(f.b) if abs(f.b) > 1e-12 else 0.0,
                "residual": f.residual,
            }
            for f in result.qualifying_fits
        ]
        return {
            "name": payload["name"],
            "confidence": result.confidence,
            "interpretation": interpretation,
            "market_state": market_state,
            "qualifying_count": len(result.qualifying_fits),
            "total_windows": result.total_windows,
            "qualifying_fits": fits,
            "processing": payload["processing"],
        }

    def company_info(self, ticker: str) -> dict[str, Any]:
        payload = build_company_info_payload(ticker)
        payload["processing"] = _full_processing(
            requested_depth="full",
            source_version="stock-company",
            view=None,
            frame=None,
        )
        return payload

    def etf_profile(self, ticker: str) -> dict[str, Any]:
        payload = build_etf_profile_payload(ticker)
        payload["processing"] = _full_processing(
            requested_depth="full",
            source_version="stock-etf-profile",
            view=None,
            frame=None,
        )
        return payload

    def earnings(self, ticker: str) -> dict[str, Any]:
        payload = build_earnings_payload(ticker)
        payload["processing"] = _full_processing(
            requested_depth="full",
            source_version="stock-earnings",
            view=None,
            frame=None,
        )
        return payload

    def financials(self, ticker: str, *, statement: str = "income", period: str = "annual") -> dict[str, Any]:
        payload = build_financial_statement_payload(ticker, statement=statement, period=period)
        payload["processing"] = _full_processing(
            requested_depth="full",
            source_version="stock-financials",
            view=None,
            frame=None,
        )
        return payload

    def growth_series(self, ticker: str) -> dict[str, Any]:
        """Revenue and EPS values with their YoY change, from the annual and quarterly income statements."""
        normalized = ticker.upper()
        tables: dict[str, dict[str, Any]] = {}
        for period in ("annual", "quarter"):
            try:
                tables[period] = self.financials(normalized, statement="income", period=period)
            except Exception:
                tables[period] = {}
        payload = build_growth_series(normalized, annual=tables["annual"], quarterly=tables["quarter"])
        payload["processing"] = _full_processing(
            requested_depth="full",
            source_version="growth-series",
            view=None,
            frame=None,
        )
        return payload

    def sec_filings(self, ticker: str) -> dict[str, Any]:
        """List recent 10-K / 10-Q / 8-K filings and registration statements for a ticker, CIK or company name.

        A query that is no ticker or CIK goes to EDGAR's entity search, and the
        filer it found is named in `matchedCompany`.
        """
        try:
            payload = build_filings_list_payload(ticker)
        except HTTPException as exc:
            match = find_company(ticker) if exc.status_code == 404 else None
            if match is None:
                raise
            payload = {**build_filings_list_payload(f"CIK{match['cik']}"), "matchedCompany": match["name"]}
        return {
            **payload,
            "processing": _full_processing(
                requested_depth="full",
                source_version="sec-filings-list",
                view=None,
                frame=None,
            ),
        }

    def sec_filing_document(
        self,
        ticker: str,
        accession: str,
        primaryDocument: str,
        *,
        form: str = "10-Q",
    ) -> dict[str, Any]:
        """Fetch a filing's structured table of contents without the full markdown body.

        Agents use this to decide which sections are worth reading before pulling
        their prose via ``sec_filing_section`` — keeps the model's working
        context small even for 60 KB+ filings.
        """
        payload = build_filing_document_payload(ticker, accession, primaryDocument, form=form)
        return {
            "ticker": payload["ticker"],
            "accession": payload["accession"],
            "primaryDocument": payload["primaryDocument"],
            "toc": payload["toc"],
            "charCount": payload["charCount"],
            "indexUrl": payload["indexUrl"],
            "documentUrl": payload["documentUrl"],
            "processing": _full_processing(
                requested_depth="full",
                source_version="sec-filing-document",
                view=None,
                frame=None,
            ),
        }

    def sec_filing_section(
        self,
        ticker: str,
        accession: str,
        primaryDocument: str,
        sectionSlug: str,
        *,
        form: str = "10-Q",
    ) -> dict[str, Any]:
        """Fetch a single section body by slug from a filing.

        Returns only the target section's markdown, keeping the agent's context
        small for iterative section-by-section analysis.
        """
        payload = build_filing_document_payload(ticker, accession, primaryDocument, form=form)
        toc = payload["toc"]
        try:
            entry = next(e for e in toc if e["slug"] == sectionSlug)
        except StopIteration as exc:
            # Surface the FULL TOC with sizes so the agent has everything it
            # needs to retry without another `sec_filing_document` round-trip.
            # Sort suggestions by charCount descending — when the intended
            # section wasn't caught by the parser (common for 10-K Item 7/8),
            # the wanted content usually lives inside the largest neighbor.
            sorted_entries = sorted(
                ({"slug": e["slug"], "text": e["text"], "charCount": e["charCount"]} for e in toc),
                key=lambda e: e["charCount"],
                reverse=True,
            )
            top_hint = ", ".join(f"{e['slug']} ({e['charCount']:,} chars, '{e['text']}')" for e in sorted_entries[:5])
            raise LookupError(
                f"Section '{sectionSlug}' not found. "
                f"Do NOT report 'section doesn't exist' — retry this tool with one of the available "
                f"slugs. The 5 largest sections in this filing are: {top_hint}. "
                f"If the user asked about earnings/financials/MD&A and no slug matches those names "
                f"directly, pick the LARGEST slug in Part II — 10-K parsers often leave MD&A and "
                f"Financial Statements inside an oversized neighbor section. "
                f"All {len(toc)} available slugs: " + ", ".join(e["slug"] for e in toc)
            ) from exc

        # Upper bound = next raw TOC entry (by ascending lineIndex), so the body
        # stops at the exact next heading in the markdown.
        lines = payload["markdown"].split("\n")
        later = [e for e in toc if e["lineIndex"] > entry["lineIndex"]]
        end_line = later[0]["lineIndex"] if later else len(lines)
        body = "\n".join(lines[entry["lineIndex"] + 1 : end_line]).strip()

        return {
            "ticker": payload["ticker"],
            "accession": payload["accession"],
            "sectionSlug": sectionSlug,
            "sectionTitle": entry["text"],
            "markdown": body,
            "charCount": len(body),
            "documentUrl": payload["documentUrl"],
            "processing": _full_processing(
                requested_depth="full",
                source_version="sec-filing-section",
                view=None,
                frame=None,
            ),
        }

    def dart_filings(
        self,
        ticker: str,
        *,
        start_date: str | None = None,
        end_date: str | None = None,
        kind: str = "A",
    ) -> dict[str, Any]:
        """List a Korean company's DART filings (periodic reports by default) with viewer links."""
        corp = dart.resolve_corp(ticker)
        filings = dart.get_dart_filings(corp["corp_code"], start_date=start_date, end_date=end_date, kind=kind)
        # Keyed by report name without a correction prefix or period ("[기재정정]분기보고서 (2026.09)" -> "분기보고서");
        # the newest period wins, then the newest receipt, so a late correction of an old period does not.
        latest_by_report: dict[str, dict[str, Any]] = {}
        for filing in filings:
            name = re.sub(r"^\[[^\]]*\]\s*", "", filing["report_nm"]).split("(")[0].strip()
            period = re.search(r"\((\d{4}\.\d{2})\)", filing["report_nm"])
            rank = (period.group(1) if period else "", filing["rcept_no"])
            current = latest_by_report.get(name)
            if name and (current is None or rank > current["_rank"]):
                latest_by_report[name] = {**filing, "_rank": rank}
        latest_by_report = {
            name: {k: v for k, v in filing.items() if k != "_rank"} for name, filing in latest_by_report.items()
        }
        return {
            "ticker": ticker.strip().upper(),
            "corpCode": corp["corp_code"],
            "corpName": corp["corp_name"],
            "stockCode": corp["stock_code"],
            "filings": filings,
            "latestByReport": latest_by_report,
            "processing": _full_processing(
                requested_depth="full",
                source_version="dart-filings-list",
                view=None,
                frame=None,
            ),
        }

    def dart_filing_document(self, rcept_no: str, *, ticker: str | None = None) -> dict[str, Any]:
        """A DART report's table of contents without the body; read sections with ``dart_filing_section``."""
        if ticker:
            dart.resolve_filing_corp(rcept_no, ticker)
        document = dart.get_dart_document(rcept_no)
        return {
            "ticker": ticker,
            "rceptNo": document["rceptNo"],
            "toc": [{key: value for key, value in e.items() if key != "lineIndex"} for e in document["toc"]],
            "charCount": document["charCount"],
            "documentUrl": document["documentUrl"],
            "processing": _full_processing(
                requested_depth="full",
                source_version="dart-filing-document",
                view=None,
                frame=None,
            ),
        }

    def dart_filing_section(self, rcept_no: str, section: str, *, ticker: str | None = None) -> dict[str, Any]:
        """One section of a DART report by TOC title or slug, including its sub-sections."""
        if ticker:
            dart.resolve_filing_corp(rcept_no, ticker)
        document = dart.get_dart_document(rcept_no)
        toc = document["toc"]
        wanted = section.strip()
        squashed = re.sub(r"\s+", "", wanted).casefold()
        entry = next((e for e in toc if e["slug"] == wanted), None)
        if entry is None:
            # A title several sections share is ambiguous; slugs are unique.
            for matches in (
                [e for e in toc if e["text"] == wanted],
                [e for e in toc if re.sub(r"\s+", "", e["text"]).casefold() == squashed],
                [e for e in toc if squashed and squashed in re.sub(r"\s+", "", e["text"]).casefold()],
            ):
                if len(matches) > 1:
                    slugs = ", ".join(e["slug"] for e in matches)
                    raise LookupError(
                        f"Section '{section}' matches {len(matches)} sections of DART filing "
                        f"{document['rceptNo']}. Retry with one of these slugs: {slugs}"
                    )
                if matches:
                    entry = matches[0]
                    break
        if entry is None:
            listing = "; ".join(f"{e['text']} ({e['charCount']:,} chars)" for e in toc)
            raise LookupError(
                f"Section '{section}' not found in DART filing {document['rceptNo']}. "
                f"Retry with one of these TOC titles: {listing}"
            )

        lines = document["markdown"].split("\n")
        later = [e for e in toc if e["lineIndex"] > entry["lineIndex"] and e["level"] <= entry["level"]]
        end_line = later[0]["lineIndex"] if later else len(lines)
        body = "\n".join(lines[entry["lineIndex"] + 1 : end_line]).strip()
        return {
            "ticker": ticker,
            "rceptNo": document["rceptNo"],
            "section": entry["slug"],
            "sectionTitle": entry["text"],
            "markdown": body,
            "charCount": len(body),
            "documentUrl": document["documentUrl"],
            "processing": _full_processing(
                requested_depth="full",
                source_version="dart-filing-section",
                view=None,
                frame=None,
            ),
        }

    def dart_financial_statements(
        self,
        ticker: str,
        year: int,
        *,
        report: str = "annual",
        fs_div: str = "CFS",
        statement: str | None = None,
    ) -> dict[str, Any]:
        """XBRL statement rows from OpenDART (fnlttSinglAcntAll), amounts in won as filed."""
        corp = dart.resolve_corp(ticker)
        report_code = dart.resolve_report_code(report)
        rows = dart.get_dart_statements(corp["corp_code"], int(year), report_code, fs_div)
        if statement:
            wanted = statement.strip().upper()
            if wanted not in dart.STATEMENT_DIVS:
                raise ValueError(f"statement must be one of {', '.join(dart.STATEMENT_DIVS)}, got '{statement}'.")
            rows = [row for row in rows if row.get("sj_div") == wanted]
        return {
            "ticker": ticker.strip().upper(),
            "corpCode": corp["corp_code"],
            "corpName": corp["corp_name"],
            "year": int(year),
            "reportCode": report_code,
            "fsDiv": fs_div.strip().upper(),
            "currency": "KRW",
            "rceptNo": rows[0].get("rcept_no") if rows else None,
            "rows": rows,
            "processing": _full_processing(
                requested_depth="full",
                source_version="dart-financial-statements",
                view=None,
                frame=None,
            ),
        }

    def filed_statements(self, ticker: str, period_end: str) -> dict[str, Any]:
        """One quarter's consolidated statements as filed (SEC 10-Q or DART report), money in millions."""
        return {
            **get_filed_statements(ticker, period_end),
            "processing": _full_processing(
                requested_depth="full",
                source_version="filed-statements",
                view=None,
                frame=None,
            ),
        }

    def portfolio(self, guru: str) -> dict[str, Any]:
        output = self._data_factory.get_portfolio_data(guru)
        # Mirror the route's `topHoldings` pre-computation so the agent and
        # the UI's treemap/ranking use the same top 8. Without this, the
        # agent would have to re-sort the full `holdings` list and could
        # diverge on ties or sort-key interpretation (DA Med-9).
        df = output.df
        if not df.empty and {"Stock", "% of Portfolio", "Recent Activity", "Updated"}.issubset(df.columns):
            top_holdings = (
                df[["Stock", "% of Portfolio", "Recent Activity", "Updated"]]
                .sort_values(by="% of Portfolio", ascending=False)
                .head(8)
                .to_dict(orient="records")
            )
        else:
            top_holdings = []
        return {
            "guru": guru,
            "info": dict(output.info),
            "holdings": df.to_dict(orient="records"),
            "topHoldings": top_holdings,
            "count": len(df),
            "processing": _full_processing(
                requested_depth="full",
                source_version="portfolio",
                view=None,
                frame=None,
            ),
        }

    def economic(self, indicators: str | Iterable[str]) -> dict[str, Any]:
        requested = (
            [item.strip() for item in indicators.split(",") if item.strip()]
            if isinstance(indicators, str)
            else [str(item).strip() for item in indicators if str(item).strip()]
        )
        results: dict[str, dict[str, Any]] = {}
        for name in requested:
            display_name = canonical_macro_name(name)
            try:
                if display_name in indicator_registry._indicators:
                    data = self._data_factory.get_economic_data(display_name)
                else:
                    raw_name = name.strip()
                    data = self._data_factory.get_fred_data(raw_name)
                    display_name = raw_name
            except Exception:
                data = TimeSeriesDataFrame.make_empty()
            if data is not None and not data.empty:
                series = [
                    {"time": str(row.get("time", "")), "value": float(row["close"])} for _, row in data.iterrows()
                ]
                results[display_name] = {
                    "name": display_name,
                    "latest_value": round(float(data["close"].iloc[-1]), 4),
                    "latest_time": str(data["time"].iloc[-1]),
                    "series": series,
                }
            else:
                results[display_name] = {
                    "name": display_name,
                    "latest_value": None,
                    "latest_time": None,
                    "series": [],
                }
        return {
            "indicators": results,
            "processing": _full_processing(
                requested_depth="full",
                source_version="economic",
                view=None,
                frame=None,
            ),
        }

    def macro_focus(
        self,
        name: str,
        *,
        depth: str = "auto",
        view: str = "daily",
        session_id: str | None = None,
    ) -> dict[str, Any]:
        """Macro summary + chart-ready series for a named instrument.

        If `session_id` is supplied and the user has stored a named series
        on that session (e.g. a custom range loaded into the macro chart
        via the market-insights page), prefer that session-local frame —
        matches `/market-insights/api/macro-info`'s behavior, where the
        frontend sends `X-Session-ID` to avoid ignoring the user's chart
        state. Without session-awareness the agent would answer questions
        about a different time range than the user was staring at.
        """
        resolved_name = canonical_macro_name(name)
        indicator_type = resolve_macro_type(resolved_name)
        if indicator_type is None:
            raise LookupError(f"Unknown macro instrument: '{resolved_name}'")

        session_frame = None
        if session_id:
            try:
                from TerraFin.interface.pages.chart.state import get_named_series

                session_frame = get_named_series(session_id).get(resolved_name)
            except Exception:
                session_frame = None

        if session_frame is not None:
            # User has a custom macro series loaded in their session. Use it
            # verbatim so agent's view matches what they're looking at.
            session_frame.name = resolved_name
            series_payload = _primary_series(session_frame, view=_normalize_view(view))
            info = build_macro_info_payload(
                resolved_name,
                get_macro_description(resolved_name),
                session_frame,
                indicator_type=indicator_type,
            )
            processing = _full_processing(
                requested_depth=_normalize_depth(depth),
                source_version="macro-session",
                view=_normalize_view(view),
                frame=session_frame,
            )
            return {
                "name": resolved_name,
                "info": info,
                "seriesType": series_payload.get("seriesType", "line"),
                "count": len(series_payload.get("data", [])),
                "data": _series_points(series_payload),
                "processing": processing,
            }

        payload = self._market_series(resolved_name, depth=depth, view=view)
        frame = payload["frame"]
        info = build_macro_info_payload(
            resolved_name,
            get_macro_description(resolved_name),
            frame,
            indicator_type=indicator_type,
        )
        return {
            "name": resolved_name,
            "info": info,
            "seriesType": payload["series"].get("seriesType", "line"),
            "count": len(payload["series"].get("data", [])),
            "data": _series_points(payload["series"]),
            "processing": payload["processing"],
        }

    def calendar_events(
        self,
        *,
        year: int,
        month: int,
        categories: str | Iterable[str] | None = None,
        limit: int | None = None,
    ) -> dict[str, Any]:
        category_filter = None
        if isinstance(categories, str) and categories.strip():
            category_filter = {item.strip() for item in categories.split(",") if item.strip()}
        elif categories is not None:
            category_filter = {str(item).strip() for item in categories if str(item).strip()}

        events = self._data_factory.get_calendar_events(
            year=year,
            month=month,
            categories=category_filter,
            limit=limit,
        )
        return {
            "events": [dict(event) for event in events],
            "count": len(events),
            "month": month,
            "year": year,
            "processing": _calendar_processing(),
        }

    def fundamental_screen(self, ticker: str) -> dict[str, Any]:
        normalized = ticker.upper()
        income = self._data_factory.get_corporate_data(normalized, "income", period="annual")
        balance = self._data_factory.get_corporate_data(normalized, "balance", period="annual")
        cashflow = self._data_factory.get_corporate_data(normalized, "cashflow", period="annual")

        result = run_fundamental_screen(
            normalized,
            income=income,
            balance=balance,
            cashflow=cashflow,
        )
        return {
            "ticker": result.ticker,
            "moat": result.moat,
            "earnings_quality": result.earnings_quality,
            "balance_sheet": result.balance_sheet,
            "capital_allocation": result.capital_allocation,
            "pricing_power": result.pricing_power,
            "warnings": result.warnings,
            "processing": _full_processing(
                requested_depth="full",
                source_version="fundamental-screen",
                view=None,
                frame=None,
            ),
        }

    def risk_profile(self, name: str, *, depth: str = "auto") -> dict[str, Any]:
        payload = self._market_series(name, depth=depth, view="daily")
        frame = payload["frame"]
        prices = extract_close_series(frame)

        benchmark_frame = self._data_factory.get_market_data("SPY")
        benchmark_prices = extract_close_series(benchmark_frame) if benchmark_frame is not None else None

        result = run_risk_profile(payload["name"], prices, benchmark_prices=benchmark_prices)
        return {
            "ticker": result.ticker,
            "tail_risk": result.tail_risk,
            "convexity": result.convexity,
            "volatility": result.volatility,
            "drawdown": result.drawdown,
            "warnings": result.warnings,
            "processing": payload["processing"],
        }

    def valuation(
        self,
        ticker: str,
        *,
        projection_years: int | None = None,
        fcf_base_source: str | None = None,
        base_growth_pct: float | None = None,
        terminal_growth_pct: float | None = None,
        beta: float | None = None,
        breakeven_year: int | None = None,
        breakeven_cash_flow_per_share: float | None = None,
        post_breakeven_growth_pct: float | None = None,
    ) -> dict[str, Any]:
        normalized = ticker.upper()
        # Build the DCF with optional overrides so the agent can mirror the
        # frontend's DCF input form (Forecast Horizon, FCF Base Source picker,
        # Turnaround Mode). When all three turnaround fields are supplied the
        # template switches to the explicit per-year schedule path; otherwise
        # the standard single-base × growth-curve model runs.
        from TerraFin.analytics.analysis.fundamental.dcf.models import StockDCFOverrides

        overrides_kwargs: dict[str, Any] = {}
        if fcf_base_source is not None:
            overrides_kwargs["fcf_base_source"] = fcf_base_source  # type: ignore[arg-type]
        # Explicit growth/discount levers so the agent can drive analyst-grade
        # scenario valuations (distinct bear/base/bull growth) — the same fields
        # the frontend DCF form exposes. Without base_growth_pct the agent could
        # only nudge the turnaround knob, so non-turnaround scenarios collapsed
        # to the single auto-derived growth curve.
        if base_growth_pct is not None:
            overrides_kwargs["base_growth_pct"] = float(base_growth_pct)
        if terminal_growth_pct is not None:
            overrides_kwargs["terminal_growth_pct"] = float(terminal_growth_pct)
        if beta is not None:
            overrides_kwargs["beta"] = float(beta)
        if breakeven_year is not None:
            overrides_kwargs["breakeven_year"] = int(breakeven_year)
        if breakeven_cash_flow_per_share is not None:
            overrides_kwargs["breakeven_cash_flow_per_share"] = float(breakeven_cash_flow_per_share)
        if post_breakeven_growth_pct is not None:
            overrides_kwargs["post_breakeven_growth_pct"] = float(post_breakeven_growth_pct)
        overrides = StockDCFOverrides(**overrides_kwargs) if overrides_kwargs else None

        dcf = build_stock_dcf_payload(
            normalized,
            overrides=overrides,
            projection_years=projection_years,
        )
        reverse_dcf = build_stock_reverse_dcf_payload(normalized)

        info = build_company_info_payload(normalized)
        trailing_pe = info.get("trailingPE")
        forward_pe = info.get("forwardPE")
        trailing_eps = info.get("trailingEps")
        current_price = info.get("currentPrice")

        balance = self._data_factory.get_corporate_data(normalized, "balance", period="annual")
        bvps = None
        graham_number = None
        if balance is not None and not balance.empty:
            equity_row = None
            shares_row = None
            for idx in balance.index:
                cl = str(idx).lower().replace(" ", "")
                if cl in ("totalstockholdersequity", "stockholdersequity", "totalequity"):
                    equity_row = idx
                if cl in ("ordinarysharesoutstanding", "sharesoutstanding", "commonstock"):
                    shares_row = idx
            if equity_row is not None and shares_row is not None and len(balance.columns) > 0:
                try:
                    eq = float(balance.loc[equity_row].iloc[-1])
                    sh = float(balance.loc[shares_row].iloc[-1])
                    if sh > 0:
                        bvps = round(eq / sh, 2)
                except (TypeError, ValueError, IndexError):
                    pass

        if trailing_eps and bvps and trailing_eps > 0 and bvps > 0:
            graham_number = round(math.sqrt(22.5 * trailing_eps * bvps), 2)

        margin_of_safety = None
        intrinsic_value = dcf.get("currentIntrinsicValue") if dcf.get("status") == "ready" else None
        if intrinsic_value and current_price and current_price > 0:
            margin_of_safety = round((intrinsic_value - current_price) / current_price * 100, 2)

        # Pass the full route payloads through verbatim so the agent sees the
        # exact same `DCFValuationResponse` / `ReverseDCFResponse` structure
        # that renders in the frontend's DcfValuationPanel — scenarios,
        # sensitivity matrix, methods, rateCurve, dataQuality, all of it.
        # Previously this method cherry-picked 4 fields from each, which
        # broke user↔agent view parity (audit: DA High-1, High-2).
        return {
            "ticker": normalized,
            "dcf": dcf,
            "reverseDcf": reverse_dcf,
            "relative": {
                "trailingPE": trailing_pe,
                "forwardPE": forward_pe,
                "priceToBook": (round(current_price / bvps, 2) if current_price and bvps and bvps > 0 else None),
            },
            "grahamNumber": graham_number,
            "marginOfSafetyPct": margin_of_safety,
            "currentPrice": current_price,
            "processing": _full_processing(
                requested_depth="full",
                source_version="valuation",
                view=None,
                frame=None,
            ),
        }

    # -----------------------------------------------------------------
    # Capabilities that expose standalone widgets the dashboard and
    # market-insights pages render. Before these existed, the agent
    # could not answer questions about data the user was clearly
    # looking at (Fear & Greed, S&P 500 DCF, beta R², top companies,
    # regime summary, trailing-forward P/E). Every method here returns
    # the route's payload verbatim (camelCase intact) so the agent
    # sees the same fields the frontend renders.
    # -----------------------------------------------------------------

    def fear_greed(self) -> dict[str, Any]:
        """CNN Fear & Greed index — matches `/terminal/api/fear-greed`."""
        payload = dict(self._data_factory.get_panel_data("fear_greed"))
        payload["processing"] = _full_processing(
            requested_depth="full",
            source_version="fear-greed",
            view=None,
            frame=None,
        )
        return payload

    def sp500_dcf(self) -> dict[str, Any]:
        """Full S&P 500 DCF — matches `/market-insights/api/dcf/sp500`.

        Returns the same DCFValuationResponse shape (scenarios, sensitivity,
        methods, rateCurve, dataQuality) the SP500 DCF panel renders.
        """
        payload = dict(build_sp500_dcf_payload())
        payload["processing"] = _full_processing(
            requested_depth="full",
            source_version="sp500-dcf",
            view=None,
            frame=None,
        )
        return payload

    def beta_estimate(self, ticker: str) -> dict[str, Any]:
        """5-year monthly beta estimate — matches `/stock/api/beta-estimate`.

        Returns beta, adjusted beta, R², observations, benchmark, warnings.
        The `company_info` tool only surfaces a string `beta` field; use this
        capability when you need the statistical quality of the estimate.
        """
        payload = dict(build_beta_estimate_payload(ticker))
        payload["processing"] = _full_processing(
            requested_depth="full",
            source_version="beta-estimate",
            view=None,
            frame=None,
        )
        return payload

    def top_companies(self) -> dict[str, Any]:
        """Market-insights top-companies list — matches `/market-insights/api/top-companies`."""
        try:
            companies = self._data_factory.get_panel_data("top_companies")
        except Exception:
            companies = []
        return {
            "companies": companies,
            "count": len(companies),
            "processing": _full_processing(
                requested_depth="full",
                source_version="top-companies",
                view=None,
                frame=None,
            ),
        }

    def sector_strength(self) -> dict[str, Any]:
        """Sector and sub-sector relative strength — matches `/market-insights/api/sector-strength`."""
        from TerraFin.interface.pages.market_insights.sector_strength import build_sector_strength_payload

        return {
            **build_sector_strength_payload(),
            "processing": _full_processing(
                requested_depth="full",
                source_version="sector-strength",
                view=None,
                frame=None,
            ),
        }

    def fcf_history(self, ticker: str, years: int = 10) -> dict[str, Any]:
        """FCF history candidates — matches `/agent/api/fcf-history`."""
        from TerraFin.interface.pages.stock.payloads import build_fcf_history_payload

        return build_fcf_history_payload(ticker, years=years)

    def similarity_search(
        self,
        ticker: str,
        universe: str = "sp500+nasdaq100+kospi200",
        period: str = "1y",
        top_n: int = 20,
    ) -> dict[str, Any]:
        """Chart-pattern similarity search against a universe of stocks."""
        from TerraFin.analytics.similarity.pool import get_pool
        from TerraFin.analytics.similarity.scorer import score_pool

        chunk = self._data_factory.get_recent_history(ticker, period=period)
        if chunk.frame.empty:
            raise ValueError(f"Insufficient price data for {ticker}")
        target = chunk.frame.set_index("time")["close"].ffill().dropna()
        if len(target) < 20:
            raise ValueError(f"Insufficient price data for {ticker}")

        pool = get_pool(universe)
        prices = dict(pool.prices())  # copy — don't mutate cached dict
        prices.pop(ticker, None)
        results = score_pool(target, prices, names=pool.names(), top_n=top_n)
        return {
            "ticker": ticker,
            "period": period,
            "pool": pool.info(),
            "results": [
                {
                    "symbol": r.symbol,
                    "name": r.name,
                    "score": r.score,
                    "matchStart": r.match_start,
                    "matchEnd": r.match_end,
                    "overlapDays": r.overlap_days,
                }
                for r in results
            ],
            "count": len(results),
        }

    def market_regime(self) -> dict[str, Any]:
        """Market regime summary — matches `/market-insights/api/regime`.

        The route currently returns a static placeholder; the agent sees the
        same placeholder so the two views never diverge. If the route is
        upgraded to a real regime model later, this capability will
        automatically reflect the change without code edits here.
        """
        # Mirror the route's placeholder exactly — user↔agent parity trumps
        # "placeholder data should be obvious to callers". If the route is
        # updated to a real model, update both sides together.
        return {
            "summary": "Mixed regime with selective risk-taking and elevated event sensitivity.",
            "confidence": "low",
            "signals": [
                "Breadth is improving in pockets but still uneven.",
                "Macro event concentration this week can raise short-term volatility.",
                "Leadership remains concentrated in a handful of large-cap names.",
            ],
            "processing": _full_processing(
                requested_depth="full",
                source_version="market-regime-placeholder",
                view=None,
                frame=None,
            ),
        }

    def trailing_forward_pe(self) -> dict[str, Any]:
        """Trailing minus forward P/E spread — matches `/terminal/api/trailing-forward-pe-spread`."""
        payload = self._data_factory.get_panel_data("trailing_forward_pe") or {}
        summary = payload.get("summary", {}) if isinstance(payload, dict) else {}
        coverage = payload.get("coverage", {}) if isinstance(payload, dict) else {}
        history = payload.get("history", []) if isinstance(payload, dict) else []
        return {
            "date": str(payload.get("date", "")) if isinstance(payload, dict) else "",
            "description": (
                "Trailing P/E minus forward P/E, used as a rough proxy for how much "
                "future earnings expectations diverge from trailing earnings."
            ),
            "latestValue": summary.get("trailing_forward_pe_spread"),
            "usableCount": coverage.get("usable"),
            "requestedCount": coverage.get("requested"),
            "history": list(history),
            "processing": _full_processing(
                requested_depth="full",
                source_version="trailing-forward-pe",
                view=None,
                frame=None,
            ),
        }

    def market_breadth(self) -> dict[str, Any]:
        """Market breadth metrics — matches `/terminal/api/market-breadth`.

        Was previously bundled inside `market_snapshot`, which mixed a
        per-ticker view with whole-market state. Now a standalone capability
        so agent and the MarketBreadthCard widget query the same data.
        """
        metrics = self._data_factory.get_panel_data("market_breadth")
        return {
            "metrics": list(metrics),
            "newHighs": self._data_factory.get_panel_data("new_highs"),
            "processing": _full_processing(
                requested_depth="full",
                source_version="market-breadth",
                view=None,
                frame=None,
            ),
        }

    def watchlist(self) -> dict[str, Any]:
        """User's watchlist — matches the WatchlistSection dashboard widget.

        Was previously bundled inside `market_snapshot`. Standalone here so
        agent and the widget query the same list without ticker-scoped
        confusion.
        """
        snapshot = get_watchlist_service().get_watchlist_snapshot() or []
        return {
            "items": list(snapshot),
            "count": len(snapshot),
            "processing": _full_processing(
                requested_depth="full",
                source_version="watchlist",
                view=None,
                frame=None,
            ),
        }

    def _memory(self) -> AgentMemoryService:
        if not agent_memory_enabled():
            raise AgentMemoryDisabledError()
        return get_agent_memory_service()

    def market_state(self, horizon: str | None = None) -> dict[str, Any]:
        """FullMemory inspect: active MarketState claims (optional horizon filter)."""
        payload = self._memory().market_state(horizon=horizon)
        payload["processing"] = _full_processing(
            requested_depth="full",
            source_version="agent-memory-market-state",
            view=None,
            frame=None,
        )
        return payload

    def working_memory(self, focus: str | None = None) -> dict[str, Any]:
        """The memory overview the `working_memory` tool returns, for an optional focus ticker."""
        memory = self._memory()
        # A failed watchlist read projects with no symbols.
        try:
            snapshot = get_watchlist_service().get_watchlist_snapshot() or []
        except Exception:
            _logger.warning("Watchlist read failed; projecting memory without it.", exc_info=True)
            snapshot = []
        symbols = watchlist_symbols(snapshot)
        focus_ticker = str(focus or "").strip().upper() or None
        return {
            "text": memory.working_memory_text(focus_ticker=focus_ticker, watchlist_symbols=symbols),
            "focus": focus_ticker,
            "processing": _full_processing(
                requested_depth="full",
                source_version="agent-memory-working-memory",
                view=None,
                frame=None,
            ),
        }

    def holdings_snapshot(self) -> dict[str, Any]:
        """FullMemory inspect: all active holdings."""
        payload = self._memory().holdings_snapshot()
        payload["processing"] = _full_processing(
            requested_depth="full",
            source_version="agent-memory-holdings",
            view=None,
            frame=None,
        )
        return payload

    def interests_snapshot(self) -> dict[str, Any]:
        """FullMemory inspect: interest notes + live watchlist."""
        memory = self._memory()
        # A failed watchlist read still returns the notes, with an empty watchlist and a warning.
        warnings: list[str] = []
        try:
            snapshot = get_watchlist_service().get_watchlist_snapshot() or []
        except Exception as exc:
            snapshot = []
            warnings.append(
                f"Watchlist could not be read ({type(exc).__name__}: {exc}), so it is shown empty; retry later."
            )
        payload = memory.interests_snapshot(watchlist_items=list(snapshot))
        payload["warnings"] = warnings
        payload["processing"] = _full_processing(
            requested_depth="full",
            source_version="agent-memory-interests",
            view=None,
            frame=None,
        )
        return payload

    def research_notes(self, *, limit: int = 20) -> dict[str, Any]:
        """FullMemory inspect: the newest `limit` active research-run pointers, newest first."""
        notes = self._memory().research_notes()
        return {
            "research_notes": [note.to_dict() for note in notes[:limit]],
            "count": min(len(notes), limit),
            "total": len(notes),
            "processing": _full_processing(
                requested_depth="full",
                source_version="agent-memory-research-notes",
                view=None,
                frame=None,
            ),
        }

    def memory_get(self, symbol: str) -> dict[str, Any]:
        """FullMemory inspect: holding, interest note and research notes for one symbol."""
        if not str(symbol or "").strip():
            raise ValueError("symbol is required")
        payload = self._memory().memory_get(symbol)
        # A failed watchlist read still returns the memory, with on_watchlist unknown and a warning.
        warnings: list[str] = []
        try:
            watchlist = get_watchlist_service().get_watchlist_snapshot() or []
        except Exception as exc:
            watchlist = None
            warnings.append(
                f"Watchlist could not be read ({type(exc).__name__}: {exc}), so on_watchlist is unknown; retry later."
            )
        if watchlist is None:
            payload["on_watchlist"] = None
        else:
            symbols = {symbol.upper() for symbol in watchlist_symbols(watchlist)}
            payload["on_watchlist"] = payload.get("symbol") in symbols
        payload["warnings"] = warnings
        payload["processing"] = _full_processing(
            requested_depth="full",
            source_version="agent-memory-get",
            view=None,
            frame=None,
        )
        return payload

    def remember_holding(
        self,
        symbol: str,
        cost_basis: str | float | int | None = None,
        size_hint: str | None = None,
        clear_cost: bool = False,
        add_on: bool = False,
    ) -> dict[str, Any]:
        """Persist a user-stated holding, or with add_on a fill on a held name."""
        if not str(symbol or "").strip():
            raise ValueError("symbol is required")
        payload = self._memory().remember_holding(
            symbol=symbol,
            cost_basis=cost_basis,
            size_hint=size_hint,
            clear_cost=bool(clear_cost),
            add_on=bool(add_on),
            source="user_stated",
        )
        payload["processing"] = _full_processing(
            requested_depth="full",
            source_version="agent-memory-remember-holding",
            view=None,
            frame=None,
        )
        return payload

    def close_holding(self, symbol: str, forget: bool = False) -> dict[str, Any]:
        """Close a user-stated holding (sold / retracted); forget also hides it from memory."""
        if not str(symbol or "").strip():
            raise ValueError("symbol is required")
        payload = self._memory().close_holding(symbol=symbol, forget=bool(forget))
        payload["processing"] = _full_processing(
            requested_depth="full",
            source_version="agent-memory-close-holding",
            view=None,
            frame=None,
        )
        return payload

    def reset_memory(self) -> dict[str, Any]:
        """The Memory drawer's reset. Not a capability: no model or external agent can wipe memory."""
        payload = self._memory().reset()
        payload["processing"] = _full_processing(
            requested_depth="full",
            source_version="agent-memory-reset",
            view=None,
            frame=None,
        )
        return payload

    def forget_interest(self, symbol: str) -> dict[str, Any]:
        """Forget the symbol's why-note when the user no longer watches it for that reason."""
        if not str(symbol or "").strip():
            raise ValueError("symbol is required")
        payload = self._memory().forget_interest(symbol=symbol)
        payload["processing"] = _full_processing(
            requested_depth="full",
            source_version="agent-memory-forget-interest",
            view=None,
            frame=None,
        )
        return payload

    def retire_market_claim(self, horizon: str, key: str) -> dict[str, Any]:
        """Retire a MarketState claim the user says is wrong or out of date. Nothing replaces it here."""
        if not str(key or "").strip():
            raise ValueError("key is required")
        payload = self._memory().retire_market_claim(horizon=str(horizon or "").strip(), key=key)
        payload["processing"] = _full_processing(
            requested_depth="full",
            source_version="agent-memory-retire-market-claim",
            view=None,
            frame=None,
        )
        return payload

    def remember_interest(self, symbol: str, why: str | None = None) -> dict[str, Any]:
        """Persist an interest note with an optional why for a symbol on the watchlist."""
        if not str(symbol or "").strip():
            raise ValueError("symbol is required")
        memory = self._memory()
        symbol_u = symbol.strip().upper()
        watchlist = get_watchlist_service()
        # Re-read only after a failed read, so a healthy cached list is not re-read on every call.
        if hasattr(watchlist, "refresh_snapshot") and not watchlist.is_backend_configured():
            watchlist.refresh_snapshot()
        items = watchlist.get_watchlist_snapshot() or []
        # A configured Mongo that failed to answer yields the fallback list, which is not the user's watchlist.
        if getattr(getattr(watchlist, "config", None), "uri", None) and not watchlist.is_backend_configured():
            raise ValueError("The watchlist could not be read, so nothing was saved. Try again later.")
        if symbol_u not in {s.upper() for s in watchlist_symbols(items)}:
            raise ValueError(
                f"{symbol_u} is not on the watchlist. Check the ticker with the watchlist tool. "
                "If it is absent, the user must add it there first."
            )
        payload = memory.remember_interest(symbol=symbol_u, why=why)
        payload["processing"] = _full_processing(
            requested_depth="full",
            source_version="agent-memory-remember-interest",
            view=None,
            frame=None,
        )
        return payload

    def put_market_state(
        self,
        horizon: str,
        key: str,
        claim: str,
        as_of: str | None = None,
        source: str = "manual",
    ) -> dict[str, Any]:
        """Write/supersede a manual MarketState claim; newsletter rows come only from their batch writer."""
        if horizon not in MARKET_HORIZONS:
            raise ValueError(f"horizon must be {'|'.join(MARKET_HORIZONS)}")
        if not str(key or "").strip() or not str(claim or "").strip():
            raise ValueError("key and claim are required")
        if source != "manual":
            raise ValueError(f"source '{source}' is not writable here; this path writes source 'manual' only.")
        payload = self._memory().put_market_state(
            horizon=horizon,  # type: ignore[arg-type]
            key=key,
            claim=claim,
            as_of=as_of,
            source=source,
        )
        payload["processing"] = _full_processing(
            requested_depth="full",
            source_version="agent-memory-put-market-state",
            view=None,
            frame=None,
        )
        return payload
