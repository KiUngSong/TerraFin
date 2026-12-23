from dataclasses import dataclass

from TerraFin.configuration import load_terrafin_config


# Single source of truth for cache TTLs. Keyed by source-name namespace
# (per-instance suffixes like `.<TICKER>` are stripped via longest-prefix match
# in `ttl_for`). To audit a TTL, edit here.
CACHE_TTL_REGISTRY: dict[str, int] = {
    # Market — yfinance
    "yfinance.full": 86_400,
    "market.ticker_info": 86_400,
    "market.earnings": 86_400,
    "market.fund_holdings": 86_400,
    "market.listing_symbol": 30 * 86_400,
    # Consensus moves on analyst notes, not intraday.
    "market.estimates": 86_400,
    # Headlines: fresh enough for "why now" without re-fetching every call.
    "news.google": 1_800,
    # Economic — FRED
    "fred": 7 * 86_400,
    # Release-day values: well under the daily macro rebuild, so a release reaches the next rebuild.
    "fred.observations": 21_600,
    # Corporate fundamentals
    "fundamentals.yfinance": 86_400,
    # SEC EDGAR
    "sec.cik": 7 * 86_400,
    "sec.submissions": 86_400,
    "sec.submissions.history": 30 * 86_400,
    "sec.parsed": 86_400,
    "sec.accession_index": 86_400,
    "sec.exhibit": 86_400,
    "sec.filed_statements": 86_400,
    "sec.fund_holdings": 86_400,
    # OpenDART (Korean filings)
    "dart.corp_code": 7 * 86_400,
    # New filings show within a quarter of a day.
    "dart.list": 21_600,
    "dart.statements": 86_400,
    "dart.parsed": 86_400,
    "dart.filed_statements": 86_400,
    # 13F guru holdings
    "portfolio": 7 * 86_400,
    # Private-source panels
    "private.market_breadth": 21_600,
    "private.new_highs": 21_600,
    "private.trailing_forward_pe": 86_400,
    "private.cape": 7 * 86_400,
    "private.calendar": 7 * 86_400,
    "private.macro": 7 * 86_400,
    # CNN updates intraday; keep the gauge near-live. TTL sits above the 300s
    # background refresh interval (configuration.py) so the cache is always
    # served warm and a user request never blocks on the upstream call.
    "private.fear_greed": 600,
    "private.market_voices": 3_600,
    "private.top_companies": 7 * 86_400,
    # Private-source per-series
    "private.series.history": 86_400,
    "private.series.current": 3_600,
}


def ttl_for(source: str, default: int = 86_400) -> int:
    """Look up TTL by source name (longest-prefix match)."""
    if source in CACHE_TTL_REGISTRY:
        return CACHE_TTL_REGISTRY[source]
    parts = source.split(".")
    while len(parts) > 1:
        parts.pop()
        candidate = ".".join(parts)
        if candidate in CACHE_TTL_REGISTRY:
            return CACHE_TTL_REGISTRY[candidate]
    return default


@dataclass(frozen=True)
class CachePolicy:
    source: str
    mode: str
    interval_seconds: int
    schedule: str = "interval"
    slots_per_day: int = 1
    enabled: bool = True


def get_default_cache_policies() -> list[CachePolicy]:
    cache_config = load_terrafin_config().cache
    return [
        CachePolicy(
            source="private.market_breadth",
            mode="refresh",
            interval_seconds=cache_config.interval_seconds_for("market_breadth"),
            schedule="boundary",
            slots_per_day=2,
        ),
        CachePolicy(
            source="private.trailing_forward_pe",
            mode="refresh",
            interval_seconds=cache_config.interval_seconds_for("trailing_forward_pe"),
            schedule="boundary",
            slots_per_day=2,
        ),
        CachePolicy(
            source="private.cape",
            mode="refresh",
            interval_seconds=cache_config.interval_seconds_for("cape"),
            schedule="boundary",
        ),
        CachePolicy(
            source="private.calendar",
            mode="refresh",
            interval_seconds=cache_config.interval_seconds_for("calendar"),
            schedule="boundary",
        ),
        CachePolicy(
            source="private.macro",
            mode="refresh",
            interval_seconds=cache_config.interval_seconds_for("macro"),
            schedule="boundary",
        ),
        CachePolicy(
            source="private.fear_greed",
            mode="refresh",
            # Interval (not boundary) so the background thread keeps the gauge
            # live on its own — the value refreshes every interval_seconds even
            # with no client polling. CNN updates intraday; 5 min tracks it.
            interval_seconds=cache_config.interval_seconds_for("fear_greed"),
            schedule="interval",
        ),
        CachePolicy(
            source="private.top_companies",
            mode="refresh",
            interval_seconds=cache_config.interval_seconds_for("top_companies"),
            schedule="boundary",
        ),
        CachePolicy(
            source="fred.cache",
            mode="clear_only",
            interval_seconds=cache_config.interval_seconds_for("fred"),
        ),
        CachePolicy(
            source="portfolio.cache",
            mode="clear_only",
            interval_seconds=cache_config.interval_seconds_for("portfolio"),
        ),
        CachePolicy(
            source="ticker_info.cache",
            mode="clear_only",
            interval_seconds=cache_config.interval_seconds_for("ticker_info"),
        ),
        CachePolicy(
            source="sec_filings.cache",
            mode="clear_only",
            interval_seconds=cache_config.interval_seconds_for("sec_filings"),
        ),
        CachePolicy(
            source="dart_filings.cache",
            mode="clear_only",
            interval_seconds=cache_config.interval_seconds_for("dart_filings"),
        ),
        CachePolicy(
            source="estimates.cache",
            mode="clear_only",
            interval_seconds=cache_config.interval_seconds_for("estimates"),
        ),
        # The news namespace is keyed by free-form query, so it grows without
        # bound unless something prunes it.
        CachePolicy(
            source="news.cache",
            mode="clear_only",
            interval_seconds=cache_config.interval_seconds_for("news"),
        ),
    ]
