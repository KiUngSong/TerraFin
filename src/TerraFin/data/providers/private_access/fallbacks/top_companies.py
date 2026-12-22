"""yfinance-based fallback for top-companies when the private API is unavailable."""

import csv
import logging
from typing import Any

from TerraFin.data.reference import UNIVERSES_DIR


log = logging.getLogger(__name__)

_TOP_K = 50
# Yahoo's limit for one screener request.
_SCREEN_SIZE = 250
# (universe file, Yahoo region, country)
_MARKETS = (("sp500.csv", "us", "US"), ("kospi200.csv", "kr", "KR"))


def _load_companies(universe_file: str) -> dict[str, str]:
    """Return {symbol: company name} with one common stock per company."""
    companies: dict[str, str] = {}
    with open(UNIVERSES_DIR / universe_file, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            symbol = row["symbol"]
            # A KRX code ending in anything but 0 is a preferred share.
            if symbol.endswith(".KS") and symbol[5] != "0":
                continue
            # Yahoo prices each share class at the full share count, so the first class stands for the company.
            name = row["name"].split(" (Class ")[0]
            if name not in companies.values():
                companies[symbol] = name
    return companies


def _format_market_cap(value: float) -> str:
    if value >= 1e12:
        return f"${value / 1e12:.2f}T"
    return f"${value / 1e9:.2f}B"


def get_top_companies_fallback() -> list[dict[str, Any]]:
    """Return the _TOP_K largest S&P 500 and KOSPI 200 companies by USD market cap, via yfinance."""
    try:
        import yfinance as yf
    except ImportError:
        log.warning("top_companies fallback: yfinance not installed")
        return []

    rows: list[dict[str, Any]] = []
    for universe_file, region, country in _MARKETS:
        try:
            companies = _load_companies(universe_file)
            query = yf.EquityQuery("eq", ["region", region])
            quotes = yf.screen(query, sortField="intradaymarketcap", sortAsc=False, size=_SCREEN_SIZE)["quotes"]
            krw_per_usd = yf.Ticker("KRW=X").fast_info.last_price if country == "KR" else 1.0
            for quote in quotes:
                name = companies.get(quote["symbol"])
                if name and quote.get("marketCap"):
                    value = quote["marketCap"] / krw_per_usd
                    rows.append({"ticker": quote["symbol"], "name": name, "country": country, "marketCapValue": value})
        except Exception as exc:
            log.warning("top_companies fallback: %s companies failed: %s", country, exc)

    rows.sort(key=lambda r: r["marketCapValue"], reverse=True)
    return [
        {**row, "rank": rank, "marketCap": _format_market_cap(row["marketCapValue"])}
        for rank, row in enumerate(rows[:_TOP_K], start=1)
    ]
