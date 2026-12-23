"""A US fund's largest positions from its latest Form N-PORT, with swaps and futures at full value."""

import csv
import io
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import date

from TerraFin.data.cache.policy import ttl_for
from TerraFin.data.providers.market.ticker_info import find_listing_symbol, get_ticker_info

from .filing import SEC_CIK_NAMESPACE, SecEdgarUnavailableError, _fetch_json, _fetch_text


_FUND_TICKERS_URL = "https://www.sec.gov/files/company_tickers_mf.json"
_FUND_CLASSES_URL = (
    "https://www.sec.gov/files/investment/data/other/investment-company-series-class-information/"
    "investment-company-series-class-{year}.csv"
)
_FILINGS_URL = (
    "https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK={series}"
    "&type=NPORT-P&dateb=&owner=include&count=10&output=atom"
)
_SERIES_SOURCE = "sec.cik.fund_series"
_HOLDINGS_PREFIX = "sec.fund_holdings"
_NPORT = {"n": "http://www.sec.gov/edgar/nport"}
_ATOM = {"a": "http://www.w3.org/2005/Atom"}
_CASH_CATEGORIES = ("STIV", "RA")
_TOP = 10
# A fund reports every quarter, within 60 days of its end.
_MAX_REPORT_AGE_DAYS = 200


def get_fund_reported_holdings(ticker: str) -> dict | None:
    """Return ``{"date", "holdings"}`` from the fund's latest SEC report, or ``None`` without one.

    Each holding is {"symbol", "name", "weightPct"}; ``symbol`` is ``None`` for a bond, an index
    or an unlisted security. Weights are of net assets, so a leveraged fund adds up to more than
    100 and a short position is negative. Cash funds and repos are left out.
    """
    from TerraFin.data.cache.manager import CachePayloadSpec
    from TerraFin.data.cache.registry import get_cache_manager

    ticker = ticker.upper()
    source = f"{_HOLDINGS_PREFIX}.{ticker}"
    manager = get_cache_manager()
    manager.register_payload(
        CachePayloadSpec(
            source=source,
            namespace=_HOLDINGS_PREFIX,
            key=ticker,
            ttl_seconds=ttl_for(_HOLDINGS_PREFIX),
            fetch_fn=lambda: _fetch_reported_holdings(ticker),
            fallback_fn=lambda: {},
        )
    )
    payload = manager.get_payload(source).payload
    if not payload.get("holdings"):
        return None
    with ThreadPoolExecutor(max_workers=5) as pool:
        symbols = pool.map(lambda p: find_listing_symbol(p["id"]) if p["id"] else None, payload["holdings"])
        holdings = [
            {"symbol": symbol, "name": p["name"], "weightPct": p["weightPct"]}
            for symbol, p in zip(symbols, payload["holdings"])
        ]
    return {"date": payload["date"], "holdings": holdings}


def _fund_series() -> dict[str, str]:
    """SEC series id by fund ticker, and by lower-case fund name for funds listed without a ticker."""
    from TerraFin.data.cache.manager import CachePayloadSpec
    from TerraFin.data.cache.registry import get_cache_manager

    manager = get_cache_manager()
    manager.register_payload(
        CachePayloadSpec(
            source=_SERIES_SOURCE,
            namespace=SEC_CIK_NAMESPACE,
            key="fund_series",
            ttl_seconds=ttl_for("sec.cik"),
            fetch_fn=_fetch_fund_series,
        )
    )
    return manager.get_payload(_SERIES_SOURCE).payload


def _fetch_fund_series() -> dict[str, str]:
    # Each list misses funds the other has. The yearly one comes out mid-year.
    year = date.today().year
    try:
        classes = _fetch_text(_FUND_CLASSES_URL.format(year=year))
    except SecEdgarUnavailableError:
        classes = _fetch_text(_FUND_CLASSES_URL.format(year=year - 1))
    series: dict[str, str] = {}
    shared_names = set()
    for row in csv.DictReader(io.StringIO(classes)):
        key = row["Class Ticker"] or row["Series Name"].lower()
        if series.setdefault(key, row["Series ID"]) != row["Series ID"]:
            shared_names.add(key)
    for key in shared_names:
        del series[key]
    listed = _fetch_json(_FUND_TICKERS_URL, host_url="www.sec.gov")
    symbol, series_id = listed["fields"].index("symbol"), listed["fields"].index("seriesId")
    return series | {row[symbol]: row[series_id] for row in listed["data"]}


def _fetch_reported_holdings(ticker: str) -> dict:
    known = _fund_series()
    series = known.get(ticker)
    if series is None:
        name = get_ticker_info(ticker).get("longName")
        if not name:
            raise LookupError(f"No fund name found for {ticker}")
        series = known.get(name.lower())
    if series is None:
        return {"date": None, "holdings": []}
    filing = ET.fromstring(_fetch_text(_FILINGS_URL.format(series=series))).findtext(
        ".//a:filing-href", namespaces=_ATOM
    )
    if filing is None:
        return {"date": None, "holdings": []}
    report = ET.fromstring(_fetch_text(f"{filing.rsplit('/', 1)[0]}/primary_doc.xml"))
    report_date = report.findtext(".//n:repPdDate", namespaces=_NPORT)
    # EDGAR sometimes serves an old copy of the filing list. Raising keeps it out of the cache.
    if (date.today() - date.fromisoformat(report_date)).days > _MAX_REPORT_AGE_DAYS:
        raise SecEdgarUnavailableError(
            f"The latest SEC fund report found for {ticker} is from {report_date}. Retry later."
        )
    positions = _largest_positions(report)
    return {"date": report_date, "holdings": positions}


def _largest_positions(report: ET.Element) -> list[dict]:
    """The largest positions, adding shares, swaps and futures on the same security together.

    Empty when the filing states its swaps in shares: their value is then unknown.
    """
    net_assets = float(report.findtext(".//n:netAssets", namespaces=_NPORT))
    positions: dict[str, dict] = {}
    key_by_ticker: dict[str, str] = {}
    contracts = []
    for item in report.iterfind(".//n:invstOrSec", _NPORT):
        category = _text(item, "n:assetCat")
        if category in _CASH_CATEGORIES:
            continue
        contract = item.find("n:derivativeInfo/n:swapDeriv", _NPORT)
        if contract is None:
            contract = item.find("n:derivativeInfo/n:futrDeriv", _NPORT)
        exposure = _exposure(contract) if contract is not None else None
        if exposure is not None:
            # A share count is whole and repeats the balance. A dollar amount has cents.
            if exposure.is_integer() and abs(exposure) == abs(float(_text(item, "n:balance") or 0)):
                return []
            contracts.append((item, contract, exposure))
            continue
        name, title = _text(item, "n:name"), _text(item, "n:title")
        # A fund holds many bonds of one issuer, and none of them has a listing to look up.
        bond = category == "DBT"
        label = name or title if bond else title or name
        if label is None:
            continue
        security_id = None if bond else _identifier(item, "isin", "cusip")
        key = security_id or label
        _add(positions, key, security_id, label, float(_text(item, "n:valUSD") or 0) / net_assets)
        ticker = None if bond else _identifier(item, "ticker")
        if ticker:
            key_by_ticker[ticker] = key
    for item, contract, exposure in contracts:
        underlying = contract.find("n:descRefInstrmnt/n:otherRefInst", _NPORT)
        if underlying is not None:
            security_id = _identifier(underlying, "isin", "cusip")
            label = _text(underlying, "n:issueTitle") or _text(underlying, "n:issuerName")
            code = _identifier(underlying, "ticker")
        else:
            security_id = None
            label = _text(contract, "n:descRefInstrmnt/n:indexBasketInfo/n:indexName")
            code = _text(contract, "n:descRefInstrmnt/n:indexBasketInfo/n:indexIdentifier")
        label = label or _text(item, "n:title") or "Unnamed contract"
        key = security_id if security_id in positions else key_by_ticker.get(code) or security_id or code or label
        _add(positions, key, security_id, label, exposure / net_assets)
    return sorted(positions.values(), key=lambda p: -abs(p["weightPct"]))[:_TOP]


def _add(positions: dict[str, dict], key: str, security_id: str | None, name: str, share: float) -> None:
    position = positions.setdefault(key, {"id": security_id, "name": name, "weightPct": 0.0})
    position["weightPct"] += share * 100.0


def _exposure(contract: ET.Element) -> float | None:
    """Signed USD value a swap or future tracks, or ``None`` when the contract does not state one."""
    notional = _text(contract, "n:notionalAmt")
    # One fixed leg marks an interest rate or credit swap, which tracks no security.
    rate_swap = (contract.find("n:fixedRecDesc", _NPORT) is None) != (contract.find("n:fixedPmntDesc", _NPORT) is None)
    if notional is None or _text(contract, "n:curCd") != "USD" or rate_swap:
        return None
    # Funds mark a short in one of three ways: a negative amount, a payoff profile, or paying the return.
    short = (
        float(notional) < 0
        or _text(contract, "n:payOffProf") == "Short"
        or contract.find("n:otherPmntDesc", _NPORT) is not None
        or (_spread(contract, "n:floatingRecDesc") != 0 and _spread(contract, "n:floatingPmntDesc") == 0)
    )
    return -abs(float(notional)) if short else abs(float(notional))


def _spread(contract: ET.Element, leg: str) -> float:
    """The financing leg of a swap is the one with a spread over its rate."""
    element = contract.find(leg, _NPORT)
    return float(element.get("floatingRtSpread") or 0) if element is not None else 0.0


def _identifier(element: ET.Element, *kinds: str) -> str | None:
    for kind in kinds:
        found = element.find(f"n:identifiers/n:{kind}", _NPORT)
        value = found.get("value") if found is not None else None
        # Filers write N/A or all zeros for a missing identifier.
        if value and value != "N/A" and value.strip("0"):
            return value
    return None


def _text(element: ET.Element, path: str) -> str | None:
    value = (element.findtext(path, namespaces=_NPORT) or "").strip()
    return None if value in ("", "N/A") else value
