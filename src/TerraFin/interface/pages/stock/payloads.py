import functools
import math
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Any
from urllib.parse import quote

import pandas as pd
from fastapi import HTTPException

from TerraFin.analytics.analysis.fundamental.dcf.inputs import (
    _annual_fcf_series,
    _latest_annual_fcf,
    _latest_stock_fcf,
    _quarterly_ttm_fcf,
    _safe_float,
    _select_stock_fcf_base,
    _three_year_avg_fcf,
)
from TerraFin.analytics.analysis.risk.returns import extract_close_series
from TerraFin.data import (
    DartConfigurationError,
    DartError,
    SecEdgarError,
    build_toc,
    fetch_and_parse_filing,
    get_company_filings,
    get_data_factory,
    get_fund_reported_holdings,
    get_fund_top_holdings,
    get_ticker_earnings,
    get_ticker_info,
    get_ticker_to_cik_dict_cached,
)
from TerraFin.data.providers.corporate.filings import dart
from TerraFin.data.providers.market.yfinance import TransientMarketDataError
from TerraFin.interface.pages.market_insights.payloads import canonical_macro_name, resolve_macro_type


def _resolve_macro_name(name: str) -> str | None:
    resolved_name = canonical_macro_name(name)
    return resolved_name if resolve_macro_type(resolved_name) is not None else None


def build_company_info_payload(ticker: str) -> dict[str, Any]:
    normalized = ticker.upper()
    info = get_ticker_info(normalized)
    if not info or (
        not info.get("shortName")
        and not info.get("currentPrice")
        and not info.get("regularMarketPrice")
        and not info.get("marketCap")
    ):
        raise HTTPException(status_code=404, detail=f"No data found for ticker '{ticker}'.")

    current = info.get("currentPrice") or info.get("regularMarketPrice")
    prev_close = info.get("previousClose") or info.get("regularMarketPreviousClose")
    change_pct = None
    if current and prev_close and prev_close != 0:
        change_pct = round(((current / prev_close) - 1.0) * 100.0, 2)

    return {
        "ticker": normalized,
        "shortName": info.get("shortName"),
        "sector": info.get("sector"),
        "industry": info.get("industry"),
        "country": info.get("country"),
        "website": info.get("website"),
        "marketCap": info.get("marketCap"),
        "trailingPE": info.get("trailingPE"),
        "forwardPE": info.get("forwardPE"),
        "trailingEps": info.get("trailingEps"),
        "forwardEps": info.get("forwardEps"),
        "dividendYield": info.get("dividendYield"),
        "fiftyTwoWeekHigh": info.get("fiftyTwoWeekHigh"),
        "fiftyTwoWeekLow": info.get("fiftyTwoWeekLow"),
        "currentPrice": current,
        "previousClose": prev_close,
        "changePercent": change_pct,
        "exchange": info.get("exchange"),
        "beta": info.get("beta"),
        "quoteType": info.get("quoteType"),
    }


def _close_series(symbol: str | None) -> pd.Series:
    if symbol is None:
        return pd.Series(dtype=float)
    try:
        return extract_close_series(get_data_factory().get_market_data(symbol))
    except (ValueError, TransientMarketDataError):
        return pd.Series(dtype=float)


def _price_performance(closes: pd.Series, sessions: pd.DatetimeIndex) -> dict[str, float | None]:
    """1M and 3M return and distance from the 52-week high, in percent, measured on the fund's *sessions*.

    Every row starts and ends on the same dates, so a stock with a newer or older last price
    still compares with the fund. All ``None`` when the stock has no price within a week of the end.
    """
    blank = {"return1M": None, "return3M": None, "offHighPct": None}
    if sessions.empty or closes.empty:
        return blank
    end = sessions[-1]
    closes = closes[closes.index <= end]
    if closes.empty or end - closes.index[-1] > pd.Timedelta(days=7):
        return blank

    def change(bars: int) -> float | None:
        start = closes.asof(sessions[-1 - bars]) if len(sessions) > bars else math.nan
        return None if math.isnan(start) else float(closes.iloc[-1] / start - 1.0) * 100.0

    year = closes[closes.index > end - pd.DateOffset(years=1)]
    return {
        "return1M": change(21),
        "return3M": change(63),
        "offHighPct": float(closes.iloc[-1] / year.max() - 1.0) * 100.0,
    }


def build_etf_profile_payload(ticker: str) -> dict[str, Any]:
    """Fund facts plus the largest holdings, each with its own price performance."""
    normalized = ticker.upper()
    info = get_ticker_info(normalized)
    if not info:
        raise HTTPException(status_code=404, detail=f"No data found for ticker '{ticker}'.")
    if info.get("quoteType") != "ETF":
        raise HTTPException(status_code=404, detail=f"'{ticker}' is not an ETF. Use company_info for a company.")

    listed = get_fund_top_holdings(normalized)
    holdings_date = None
    # A short list that does not add up to the whole fund leaves positions out.
    if len(listed or []) < 10 and not 95 <= sum(h["weightPct"] for h in listed or []) <= 105:
        reported = get_fund_reported_holdings(normalized)
        if reported:
            listed, holdings_date = reported["holdings"], reported["date"]
    with ThreadPoolExecutor(max_workers=8) as pool:
        own, *rest = pool.map(_close_series, [normalized, *(h["symbol"] for h in listed or [])])
    sessions = own.index
    holdings = [{**holding, **_price_performance(closes, sessions)} for holding, closes in zip(listed or [], rest)]
    fund_yield = _safe_float(info.get("yield"))
    return {
        "ticker": normalized,
        "name": info.get("longName") or info.get("shortName"),
        "category": info.get("category"),
        "expenseRatioPct": info.get("netExpenseRatio"),
        "totalAssets": info.get("totalAssets"),
        "yieldPct": fund_yield * 100.0 if fund_yield is not None else None,
        "asOf": None if own.empty else sessions[-1].date().isoformat(),
        **_price_performance(own, sessions),
        "holdingsStatus": "unavailable" if listed is None else "top" if listed else "none",
        "holdingsDate": holdings_date,
        "coveragePct": sum(h["weightPct"] for h in holdings),
        "holdings": holdings,
    }


def build_earnings_payload(ticker: str) -> dict[str, Any]:
    normalized = ticker.upper()
    records = get_ticker_earnings(normalized)
    if not records:
        raise HTTPException(status_code=404, detail=f"No data found for ticker '{ticker}'.")
    return {
        "ticker": normalized,
        "earnings": [dict(record) for record in records],
    }


def build_fcf_history_payload(ticker: str, *, years: int = 10) -> dict[str, Any]:
    """Annual FCF + FCF/share series and TTM FCF/share.

    Per-year shares are not reliably available from yfinance cashflow data, so
    every year is divided by current sharesOutstanding. Acceptable for
    visualization (helps users gauge what a "realistic" FCF/share looks like
    for the company), not for precise per-year ownership accounting. The
    response carries a `sharesNote` so the client can disclose this caveat.
    """
    normalized = ticker.upper()
    info = get_ticker_info(normalized) or {}
    shares_outstanding = _safe_float(info.get("sharesOutstanding"))

    factory = get_data_factory()
    cashflow_quarter = factory.get_corporate_data(normalized, "cashflow", period="quarter")
    cashflow_annual = factory.get_corporate_data(normalized, "cashflow", period="annual")
    annual_series = _annual_fcf_series(cashflow_annual)
    ttm_fcf, ttm_source = _latest_stock_fcf(cashflow_quarter, cashflow_annual)

    import math

    def _finite_or_none(value: Any) -> float | None:
        try:
            parsed = float(value) if value is not None else None
        except (TypeError, ValueError):
            return None
        if parsed is None or not math.isfinite(parsed):
            return None
        return parsed

    history: list[dict[str, Any]] = []
    if annual_series is not None and cashflow_annual is not None and len(cashflow_annual.columns) > 0:
        dates = [str(c) for c in cashflow_annual.columns]
        for date_value, fcf_value in zip(dates[:years], annual_series.head(years).tolist()):
            fcf_float = _finite_or_none(fcf_value)
            year_label = str(date_value)[:4] if date_value else None
            fcf_per_share = (
                fcf_float / shares_outstanding
                if fcf_float is not None and shares_outstanding and shares_outstanding > 0
                else None
            )
            history.append(
                {
                    "year": year_label,
                    "fcf": fcf_float,
                    "fcfPerShare": fcf_per_share,
                }
            )

    def _per_share(total: float | None) -> float | None:
        if total is None or not shares_outstanding or shares_outstanding <= 0:
            return None
        return total / shares_outstanding

    ttm_fcf_per_share = _finite_or_none(_per_share(ttm_fcf))
    three_year_avg = _finite_or_none(_per_share(_three_year_avg_fcf(cashflow_annual)))
    latest_annual = _finite_or_none(_per_share(_latest_annual_fcf(cashflow_annual)))
    ttm_per_share_candidate = _finite_or_none(_per_share(_quarterly_ttm_fcf(cashflow_quarter)))

    # Rolling TTM series — each point is a "trailing 12 months of FCF" ending
    # at a specific date. We assemble two sources:
    #   (a) Annual year-end values: by definition the annual FCF for fiscal
    #       year Y equals the TTM at that year's end date. Gives us 4-5 points
    #       spread across years.
    #   (b) Quarterly windows from yfinance's last 5-6 quarters: 1-3 additional
    #       interim points (e.g., 25Q3) that fill in between year-ends.
    # Combined, we get 6-7 points spanning multiple years.
    rolling_ttm: list[dict[str, Any]] = []
    seen_dates: set[str] = set()

    # (a) Annual year-ends. Walk oldest → newest so the resulting list is
    # chronological once we extend with quarterly points and sort.
    if annual_series is not None and cashflow_annual is not None and len(cashflow_annual.columns) > 0:
        annual_dates = [str(c) for c in cashflow_annual.columns]
        for date_value, fcf_value in zip(
            reversed(annual_dates[:years]),
            reversed(annual_series.head(years).tolist()),
        ):
            fcf_float = _finite_or_none(fcf_value)
            if fcf_float is None or not date_value:
                continue
            iso = str(date_value)[:10]
            per_share = _finite_or_none(_per_share(fcf_float))
            if per_share is None:
                continue
            rolling_ttm.append({"asOf": iso, "fcfPerShare": per_share})
            seen_dates.add(iso)

    # (b) Quarterly rolling windows.
    if cashflow_quarter is not None:
        quarter_series = _annual_fcf_series(cashflow_quarter)
        if quarter_series is not None and len(cashflow_quarter.columns) > 0:
            quarter_dates = [str(c) for c in cashflow_quarter.columns]
            n = len(quarter_series)
            for end_idx in range(n - 4, -1, -1):
                window = quarter_series.iloc[end_idx : end_idx + 4]
                if window.dropna().shape[0] < 4:
                    continue
                date_value = quarter_dates[end_idx] if end_idx < len(quarter_dates) else None
                if not date_value:
                    continue
                iso = str(date_value)[:10]
                if iso in seen_dates:
                    continue  # already covered by an annual year-end
                window_sum = float(window.sum())
                per_share = _finite_or_none(_per_share(window_sum))
                if per_share is None:
                    continue
                rolling_ttm.append({"asOf": iso, "fcfPerShare": per_share})
                seen_dates.add(iso)

    rolling_ttm.sort(key=lambda p: p["asOf"])

    # Which source would "auto" resolve to given current data? Used by the UI to show
    # "Auto → 3yr Avg" so the user knows what Auto is actually picking.
    _, auto_selected_source = _select_stock_fcf_base(cashflow_quarter, cashflow_annual, source="auto")

    return {
        "ticker": normalized,
        "sharesOutstanding": shares_outstanding,
        "ttmFcfPerShare": ttm_fcf_per_share,
        "ttmSource": ttm_source,
        "rollingTtm": rolling_ttm,
        "candidates": {
            "threeYearAvg": three_year_avg,
            "latestAnnual": latest_annual,
            "ttm": ttm_per_share_candidate,
        },
        "autoSelectedSource": auto_selected_source,
        "sharesNote": (
            "Per-year FCF/share is computed using current sharesOutstanding; "
            "historical share counts are not used and so dilution/buybacks "
            "are not reflected year-over-year."
        ),
        "history": list(reversed(history)),  # oldest first for left-to-right plotting
    }


def build_financial_statement_payload(
    ticker: str,
    statement: str = "income",
    period: str = "annual",
) -> dict[str, Any]:
    normalized = ticker.upper()
    try:
        df = get_data_factory().get_corporate_data(normalized, statement, period)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Failed to fetch financials: {exc}") from exc

    if df is None or df.empty:
        return {
            "ticker": normalized,
            "statement": statement,
            "period": period,
            "columns": [],
            "rows": [],
        }

    import math

    def _clean(value: Any) -> Any:
        if value is None:
            return None
        if isinstance(value, float) and not math.isfinite(value):
            return None
        return value

    return {
        "ticker": normalized,
        "statement": statement,
        "period": period,
        "columns": [str(column) for column in df.columns],
        "rows": [
            {
                "label": str(idx),
                "values": {str(column): _clean(df.at[idx, column]) for column in df.columns},
            }
            for idx in df.index
        ],
    }


def resolve_ticker_query(query: str) -> dict[str, str]:
    name = query.strip()
    macro_name = _resolve_macro_name(name)
    if macro_name:
        # Percent-encode: macro names like "S&P 500" contain `&`/spaces that
        # otherwise split the URL (browser reads `?ticker=S` and drops the rest).
        return {"type": "macro", "name": macro_name, "path": f"/market-insights?ticker={quote(macro_name, safe='')}"}

    upper = name.upper()
    return {"type": "stock", "name": upper, "path": f"/stock/{quote(upper, safe='')}"}


# ---------------------------------------------------------------------------
# SEC filings
# ---------------------------------------------------------------------------


def _edgar_urls(cik: int, accession_number: str, primary_doc: str) -> dict[str, str]:
    acc_clean = accession_number.replace("-", "")
    cik_padded = str(cik).zfill(10)
    archive_base = f"https://www.sec.gov/Archives/edgar/data/{cik_padded}/{acc_clean}"
    # Human-facing link: SEC's inline-XBRL viewer (`/ix?doc=/Archives/...`).
    # This is the URL you get when you click a filing on EDGAR — it wraps the
    # primary document in SEC's viewer UI with proper styling and navigation,
    # working for both iXBRL-tagged and plain HTML filings.
    # `indexUrl` still points at the raw directory listing for debugging and
    # file-level access.
    if primary_doc:
        document_url = f"https://www.sec.gov/ix?doc=/Archives/edgar/data/{cik_padded}/{acc_clean}/{primary_doc}"
    else:
        document_url = f"{archive_base}/"
    return {
        "indexUrl": f"{archive_base}/",
        "documentUrl": document_url,
    }


# A CIK passed in place of a ticker, for a filer with no ticker yet. The prefix
# keeps a bare numeric ticker (a 6-digit KRX code) from being read as a CIK.
_CIK_TICKER_RE = re.compile(r"CIK0*(\d{1,10})", re.IGNORECASE)


def _resolve_cik(ticker: str) -> int:
    """The CIK for a ticker, or for `CIK<digits>`."""
    text = ticker.strip()
    cik = get_ticker_to_cik_dict_cached().get(text.upper())
    if cik is None and (as_cik := _CIK_TICKER_RE.fullmatch(text)):
        cik = int(as_cik.group(1))
    if cik is None:
        raise HTTPException(status_code=404, detail=f"CIK not found for ticker '{ticker}'.")
    return int(cik)


def build_filings_list_payload(ticker: str, *, limit: int = 20, years: int | None = None) -> dict[str, Any]:
    """List recent 10-K / 10-Q / 8-K filings and registration statements with EDGAR links.

    `ticker` may also be `CIK<digits>`. `years` lists every filing from this calendar year and the `years - 1`
    before it instead of the newest `limit`.
    """
    normalized = ticker.upper()
    cik = _resolve_cik(ticker)
    try:
        df = get_company_filings(cik, include_8k=True, include_registration=True)
    except SecEdgarError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    # EDGAR's recent block holds 1000 filings of every form, which for a heavy filer can end inside the window.
    if years and df is not None and not df.empty and str(df["filingDate"].min()) > _window_start(years):
        try:
            df = get_company_filings(
                cik,
                include_8k=True,
                include_registration=True,
                include_history=True,
                history_since=_window_start(years),
            )
        except SecEdgarError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

    if df is None or df.empty:
        return {"ticker": normalized, "cik": cik, "forms": [], "filings": []}

    df = df.sort_values("filingDate", ascending=False)

    every_filing: list[dict[str, Any]] = []
    for _, row in df.iterrows():
        accession = str(row.get("accessionNumber", ""))
        primary_doc = str(row.get("primaryDocument", ""))
        urls = _edgar_urls(cik, accession, primary_doc)
        every_filing.append(
            {
                "accession": accession,
                "form": str(row.get("form", "")),
                "filingDate": str(row.get("filingDate", "")),
                "reportDate": str(row.get("reportDate", "")) or None,
                "primaryDocument": primary_doc,
                "primaryDocDescription": str(row.get("primaryDocDescription", "")) or None,
                "indexUrl": urls["indexUrl"],
                "documentUrl": urls["documentUrl"],
            }
        )

    if years:
        since = _window_start(years)
        filings = [f for f in every_filing if f["filingDate"] >= since]
    else:
        filings = every_filing[:limit]

    # Forms present in this result, in canonical order (10-K first, then 10-Q, 8-K,
    # the prospectus forms, then anything else). Lets the frontend build a form dropdown without
    # guessing what exists for this ticker (e.g. 20-F for foreign filers).
    seen: list[str] = []
    for f in filings:
        form = f["form"]
        if form and form not in seen:
            seen.append(form)
    priority = {"10-K": 0, "10-K/A": 1, "10-Q": 2, "10-Q/A": 3, "8-K": 4, "8-K/A": 5,
                "424B4": 6, "424B1": 7, "S-1/A": 8, "S-1": 9, "F-1/A": 10, "F-1": 11}
    seen.sort(key=lambda f: priority.get(f, 100))

    # Per-form shortcut so an agent can do `latestByForm["10-K"]` directly
    # instead of scanning a chronological list that mixes 8-Ks in front of
    # quarterly/annual filings. Each entry carries enough to call
    # `sec_filing_section` / `sec_filing_document` with no follow-up. It covers
    # every filing, so a registration statement older than the newest `limit`
    # filings still has an entry.
    latest_by_form: dict[str, dict[str, Any]] = {}
    for f in every_filing:
        form = f["form"]
        if form and form not in latest_by_form:
            latest_by_form[form] = {
                "accession": f["accession"],
                "primaryDocument": f["primaryDocument"],
                "filingDate": f["filingDate"],
                "reportDate": f["reportDate"],
                "documentUrl": f["documentUrl"],
            }

    return {
        "ticker": normalized,
        "cik": cik,
        "forms": seen,
        "filings": filings,
        "latestByForm": latest_by_form,
    }


# Both filing cards list this calendar year and the two before it.
FILING_CARD_YEARS = 3


def _window_start(years: int) -> str:
    """January 1st of the year `years - 1` before this one, as YYYY-MM-DD."""
    return f"{datetime.now().year - years + 1}-01-01"


def _dart_corp(ticker: str) -> dict[str, str]:
    """The DART company for a KRX ticker; 404 when there is none or no OpenDART key, so the card hides."""
    try:
        return dart.resolve_corp(ticker)
    except (DartConfigurationError, LookupError, ValueError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except DartError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


def build_dart_filings_list_payload(ticker: str) -> dict[str, Any]:
    """A Korean company's periodic reports (사업/반기/분기보고서) and 주요사항보고서 in the window, newest first."""
    corp = _dart_corp(ticker)
    start = _window_start(FILING_CARD_YEARS)
    try:
        # A is periodic reports, B major-event reports (the 8-K counterpart).
        rows = [
            row for kind in ("A", "B") for row in dart.get_dart_filings(corp["corp_code"], start_date=start, kind=kind)
        ]
    except DartError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    rows.sort(key=lambda row: row["rcept_no"], reverse=True)
    filings = []
    for row in rows:
        name = row["report_nm"]
        period = re.search(r"\((\d{4}\.\d{2})\)", name)
        rcept_dt = row["rcept_dt"]
        filings.append(
            {
                "rceptNo": row["rcept_no"],
                "report": re.sub(r"^\[[^\]]*\]\s*", "", name).split("(")[0].strip(),
                "reportName": name,
                "filingDate": f"{rcept_dt[:4]}-{rcept_dt[4:6]}-{rcept_dt[6:]}",
                "period": period.group(1) if period else None,
                "documentUrl": dart.VIEWER_URL.format(rcept_no=row["rcept_no"]),
            }
        )
    # Periodic reports first, annual before half-year before quarterly, so the dropdown opens on one of them.
    order = {"사업보고서": 0, "반기보고서": 1, "분기보고서": 2}
    reports = sorted(dict.fromkeys(f["report"] for f in filings if f["report"]), key=lambda r: order.get(r, 3))
    return {"ticker": ticker.upper(), "corpName": corp["corp_name"], "reports": reports, "filings": filings}


def build_dart_filing_document_payload(ticker: str, rcept_no: str) -> dict[str, Any]:
    """A DART report as markdown with a TOC down to numbered items (I. 회사의 개요 > 1. 회사의 개요)."""
    _dart_corp(ticker)
    try:
        dart.resolve_filing_corp(rcept_no, ticker)
        markdown = dart.get_dart_markdown(rcept_no)
    except DartError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    rcept_no = rcept_no.strip()
    # Levels 1-3 are the report, its parts and their items; deeper headings stay inside an item's body.
    toc = [
        {
            "level": entry["level"],
            "text": entry["text"],
            "lineIndex": entry["line_index"],
            "slug": entry["slug"],
            "charCount": entry["char_count"],
        }
        for entry in build_toc(markdown, max_level=3)
    ]
    return {
        "ticker": ticker.upper(),
        "rceptNo": rcept_no,
        "markdown": markdown,
        "toc": toc,
        "charCount": len(markdown),
        "documentUrl": dart.VIEWER_URL.format(rcept_no=rcept_no),
    }


@functools.lru_cache(maxsize=32)
def build_filing_document_payload(
    ticker: str,
    accession: str,
    primary_document: str,
    *,
    form: str = "10-Q",
    include_images: bool = False,
) -> dict[str, Any]:
    """Fetch + parse a specific filing, returning the markdown body plus a TOC."""
    normalized = ticker.upper()
    cik = _resolve_cik(normalized)

    acc_clean = accession.replace("-", "")
    if not primary_document:
        raise HTTPException(status_code=400, detail="primaryDocument is required.")

    try:
        # 8-K branch appends EX-99.x exhibit bodies (earnings PR / CFO commentary)
        # so the dashboard shows the substantive content, not just the cover sheet.
        markdown = fetch_and_parse_filing(
            cik, acc_clean, primary_document, form, include_images,
        )
    except SecEdgarError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except ValueError as exc:
        # Unsupported form (e.g., a DEF 14A passed through) — raw fallback.
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    # `max_level=2` keeps the sidebar compact (Part/Item scaffold only).
    # 8-K exhibit bodies (earnings PR / CFO commentary) emit their own
    # section structure at level 3 (e.g. `### Q1 FY27 Summary`,
    # `### CFO Commentary`); bump to level 3 so those entries land in
    # the sidebar TOC. Other forms keep the compact level-2 view.
    toc_max_level = 3 if (form or "").upper().startswith("8-K") else 2
    # Normalize keys to camelCase for frontend consistency with the rest of the API.
    toc = [
        {
            "level": entry["level"],
            "text": entry["text"],
            "lineIndex": entry["line_index"],
            "slug": entry["slug"],
            "charCount": entry["char_count"],
        }
        for entry in build_toc(markdown, max_level=toc_max_level)
    ]

    urls = _edgar_urls(cik, acc_clean, primary_document)
    return {
        "ticker": normalized,
        "accession": acc_clean,
        "primaryDocument": primary_document,
        "markdown": markdown,
        "toc": toc,
        "charCount": len(markdown),
        "indexUrl": urls["indexUrl"],
        "documentUrl": urls["documentUrl"],
    }


# ---------------------------------------------------------------------------
# Income statement Sankey
# ---------------------------------------------------------------------------

# yfinance label → canonical key. Order within a tuple = preference, so we can
# fall back to alternative labels if yfinance changes its mind (it has, twice).
_INCOME_FIELD_ALIASES: dict[str, tuple[str, ...]] = {
    "revenue": ("Total Revenue", "Operating Revenue", "TotalRevenue"),
    "costOfRevenue": ("Cost Of Revenue", "Reconciled Cost Of Revenue", "CostOfRevenue"),
    "grossProfit": ("Gross Profit", "GrossProfit"),
    "operatingExpense": ("Operating Expense", "OperatingExpense", "Total Operating Expenses"),
    "researchAndDevelopment": ("Research And Development", "ResearchAndDevelopment"),
    "sellingGeneralAdmin": ("Selling General And Administration", "SellingGeneralAndAdministration"),
    "operatingIncome": ("Operating Income", "Total Operating Income As Reported", "OperatingIncome"),
    "pretaxIncome": ("Pretax Income", "PretaxIncome"),
    "taxProvision": ("Tax Provision", "TaxProvision", "Income Tax Expense Benefit"),
    "netIncome": ("Net Income", "Net Income Common Stockholders", "NetIncome"),
}


def _pick_income_value(row_map: dict[str, float], canonical: str) -> float | None:
    """Return the first non-null value among the aliases for ``canonical``."""
    for label in _INCOME_FIELD_ALIASES.get(canonical, ()):
        value = row_map.get(label)
        if value is None:
            continue
        try:
            parsed = float(value)
        except (TypeError, ValueError):
            continue
        if math.isfinite(parsed):
            return parsed
    return None


def _yoy_pct(current: float | None, prior: float | None) -> float | None:
    """Year-over-year percent change. ``None`` when either side is missing, when
    prior == 0, or when prior is NEGATIVE — a change measured from a loss or a tax
    benefit has no meaningful percentage. AMD 2026-Q2 otherwise reported tax
    '+130.2%' ($252M expense vs an $834M benefit) and operating income '+1585%'
    (vs a $134M loss); both are sign-crossing artifacts, not growth."""
    if current is None or prior is None:
        return None
    try:
        if prior <= 0:
            return None
        return ((current - prior) / prior) * 100.0
    except (TypeError, ValueError, ZeroDivisionError):
        return None


def _income_frame_to_period_map(frame) -> tuple[list[str], dict[str, dict[str, float]]]:
    """Reshape the corporate-data frame into ``(dates_newest_first, {date: {label: value}})``.

    The corporate-data ``FinancialStatementFrame`` is indexed by line item
    label with one column per report date. We index by date so we can compare
    the same period this year vs last year without DataFrame gymnastics.
    """
    if frame is None or frame.empty:
        return [], {}
    dates = [str(c) for c in frame.columns]
    by_date: dict[str, dict[str, float]] = {}
    for date in dates:
        col = frame[date]
        by_date[date] = {str(label): value for label, value in col.items()}
    # Newest-first: column 0 of FinancialStatementFrame is the most recent.
    return dates, by_date


def _sankey_metric(
    current: float | None,
    prior: float | None,
) -> dict[str, Any]:
    return {
        "value": current,
        "yoyPct": _yoy_pct(current, prior),
    }


_SANKEY_KEYS = ("revenue", "costOfRevenue", "grossProfit", "operatingExpense",
                "researchAndDevelopment", "sellingGeneralAdmin", "operatingIncome",
                "pretaxIncome", "taxProvision", "netIncome")


def _assemble_income_sankey(cur, prior, *, ticker, period, current_date, prior_date):
    """Build the {metrics, nodes, links, ...} income Sankey from resolved current +
    prior scalar maps (keyed by _SANKEY_KEYS). Shared by the yfinance path
    (build_income_sankey_payload) and the SEC-filing fallback
    (build_income_sankey_from_filing) so both emit an identical shape."""
    revenue = cur.get("revenue")
    cost_of_revenue = cur.get("costOfRevenue")
    gross_profit = cur.get("grossProfit")
    op_expense = cur.get("operatingExpense")
    rd = cur.get("researchAndDevelopment")
    sga = cur.get("sellingGeneralAdmin")
    op_income = cur.get("operatingIncome")
    pretax = cur.get("pretaxIncome")
    tax = cur.get("taxProvision")
    net_income = cur.get("netIncome")

    # Derived fallbacks — yfinance occasionally omits one or two intermediate
    # lines. Compute from the others rather than presenting a hole in the
    # diagram (Sankey balance breaks if any one is missing).
    if gross_profit is None and revenue is not None and cost_of_revenue is not None:
        gross_profit = revenue - cost_of_revenue
    if cost_of_revenue is None and revenue is not None and gross_profit is not None:
        cost_of_revenue = revenue - gross_profit
    if op_expense is None and rd is not None and sga is not None:
        op_expense = rd + sga
    if op_income is None and gross_profit is not None and op_expense is not None:
        op_income = gross_profit - op_expense
    # Tax is derived from Pretax − NI when yfinance omits the explicit line.
    if tax is None and pretax is not None and net_income is not None:
        tax = pretax - net_income
    # Other income/expense net = Pretax − OpIncome. Usually small for industrials,
    # large + negative for highly-leveraged names (interest expense). Carried as
    # its own node when material so the diagram stays balanced.
    other_net = None
    if pretax is not None and op_income is not None:
        other_net = pretax - op_income

    if revenue is None or gross_profit is None or cost_of_revenue is None:
        raise HTTPException(
            status_code=422,
            detail=(
                f"Income statement for '{ticker}' is missing required fields "
                "(revenue/gross profit/cost of revenue) — cannot build the Sankey."
            ),
        )

    # ---- nodes ---------------------------------------------------------
    # `kind` drives the frontend color palette: positive flow (revenue intake,
    # margin retention, earnings) renders green; cost/leakage renders red;
    # neutral (raw revenue, "other") renders grey.
    def _node(node_id: str, label: str, value: float | None, prior: float | None, kind: str) -> dict[str, Any]:
        return {
            "id": node_id,
            "label": label,
            "value": value,
            "yoyPct": _yoy_pct(value, prior),
            "kind": kind,
        }

    nodes: list[dict[str, Any]] = [
        _node("revenue", "Total revenue", revenue, prior.get("revenue"), "neutral"),
        _node("grossProfit", "Gross profit", gross_profit, prior.get("grossProfit"), "good"),
        # "Total cost of sales": filers also report a narrower "Cost of sales" line above
        # it (AMD: 5,073 vs 5,333, the gap being intangible amortization), so the bare
        # name sends a 10-Q lookup to a different number than the node carries.
        _node("costOfRevenue", "Total cost of sales", cost_of_revenue, prior.get("costOfRevenue"), "bad"),
    ]
    if op_income is not None:
        nodes.append(_node("operatingIncome", "Operating income", op_income, prior.get("operatingIncome"), "good"))
    if op_expense is not None:
        nodes.append(_node("operatingExpense", "Operating expenses", op_expense, prior.get("operatingExpense"), "bad"))
    if rd is not None:
        nodes.append(_node("rd", "R&D", rd, prior.get("researchAndDevelopment"), "bad"))
    if sga is not None:
        nodes.append(_node("sga", "SG&A", sga, prior.get("sellingGeneralAdmin"), "bad"))
    if net_income is not None:
        nodes.append(_node("netIncome", "Net income", net_income, prior.get("netIncome"), "good"))
    if tax is not None:
        nodes.append(_node("tax", "Taxes", tax, prior.get("taxProvision"), "bad"))
    # Only surface "Other" when the net is materially non-zero (>1% of revenue).
    # Otherwise it adds clutter for no signal.
    other_threshold = (revenue or 0) * 0.01
    if other_net is not None and abs(other_net) > other_threshold:
        kind = "good" if other_net > 0 else "bad"
        nodes.append(_node("other", "Other income / expense", other_net, None, kind))

    # ---- links ---------------------------------------------------------
    # Sankey requires non-negative link values; for "Other income" we feed the
    # signed magnitude into the diagram but flip the source so a negative
    # entry (typical: net interest expense) flows OUT of operating income, and
    # a positive entry flows IN to net income.
    links: list[dict[str, Any]] = [
        {"source": "revenue", "target": "grossProfit", "value": gross_profit},
        {"source": "revenue", "target": "costOfRevenue", "value": cost_of_revenue},
    ]

    have_opincome = op_income is not None
    have_opexpense = op_expense is not None

    if have_opincome and have_opexpense:
        links.append({"source": "grossProfit", "target": "operatingIncome", "value": op_income})
        links.append({"source": "grossProfit", "target": "operatingExpense", "value": op_expense})

    if op_expense is not None:
        if rd is not None:
            links.append({"source": "operatingExpense", "target": "rd", "value": rd})
        if sga is not None:
            links.append({"source": "operatingExpense", "target": "sga", "value": sga})
        # Residual "other opex" — anything in operating expense not captured by
        # R&D + SG&A. Apple has ~0 here; many industrials carry depreciation,
        # restructuring, etc. Surface only when material (>5% of opex).
        residual_opex = op_expense - ((rd or 0) + (sga or 0))
        if residual_opex > op_expense * 0.05:
            nodes.append(_node("otherOpex", "Other opex", residual_opex, None, "bad"))
            links.append({"source": "operatingExpense", "target": "otherOpex", "value": residual_opex})

    if have_opincome and net_income is not None:
        # Split Operating income into Net income + Taxes (+ Other when material).
        # When Other is present it routes either through OpIncome (negative net,
        # e.g. interest expense reduces OpIncome → Pretax) or into NetIncome
        # (positive net, e.g. interest income).
        if other_net is not None and abs(other_net) > other_threshold:
            if other_net < 0:
                # Treat as a cost out of OpIncome.
                links.append({"source": "operatingIncome", "target": "other", "value": abs(other_net)})
            else:
                # Treat as an inflow to Net income (rendered as a separate strand).
                links.append({"source": "other", "target": "netIncome", "value": other_net})
        if tax is not None:
            links.append({"source": "operatingIncome", "target": "tax", "value": max(tax, 0.0)})
        # Net income link value = whatever's left of OpIncome after taxes (+ any
        # negative Other). Compute explicitly to keep the diagram balanced even
        # when yfinance's NI doesn't match the arithmetic.
        net_link = op_income - max(tax or 0, 0.0) - (abs(other_net) if (other_net or 0) < 0 else 0.0)
        if net_link > 0:
            links.append({"source": "operatingIncome", "target": "netIncome", "value": net_link})

    # Flat metrics map for the summary KPI row above the diagram. Carries the
    # same Y/Y deltas as the nodes for code-path consistency.
    metrics = {
        "revenue": _sankey_metric(revenue, prior.get("revenue")),
        "grossProfit": _sankey_metric(gross_profit, prior.get("grossProfit")),
        "costOfRevenue": _sankey_metric(cost_of_revenue, prior.get("costOfRevenue")),
        "operatingIncome": _sankey_metric(op_income, prior.get("operatingIncome")),
        "operatingExpense": _sankey_metric(op_expense, prior.get("operatingExpense")),
        "researchAndDevelopment": _sankey_metric(rd, prior.get("researchAndDevelopment")),
        "sellingGeneralAdmin": _sankey_metric(sga, prior.get("sellingGeneralAdmin")),
        "netIncome": _sankey_metric(net_income, prior.get("netIncome")),
        "taxProvision": _sankey_metric(tax, prior.get("taxProvision")),
    }

    return {
        "ticker": ticker,
        "period": period,
        "asOf": current_date,
        "priorAsOf": prior_date,
        "metrics": metrics,
        "nodes": nodes,
        "links": links,
    }


def build_income_sankey_payload(ticker: str, *, period: str = "quarter") -> dict[str, Any]:
    """Build the income-statement Sankey payload for a single ticker.

    Returns ``nodes`` and ``links`` ready to feed @nivo/sankey, plus a flat
    ``metrics`` map keyed by canonical line item so the UI can render the
    summary KPI row without re-deriving values from the diagram. Each metric
    carries the absolute value and Y/Y delta (vs the same-quarter-prior-year
    when ``period == "quarter"``, vs the prior fiscal year for ``"annual"``).

    Raises HTTPException(404) when no statement rows are available — typically
    a non-equity ticker (ETF, index) or a name yfinance does not cover.
    """
    if period not in ("quarter", "annual"):
        raise HTTPException(status_code=400, detail="period must be 'quarter' or 'annual'")
    normalized = ticker.upper()

    factory = get_data_factory()
    frame = factory.get_corporate_data(normalized, "income", period=period)
    dates, by_date = _income_frame_to_period_map(frame)
    if not dates:
        raise HTTPException(status_code=404, detail=f"No income statement data for '{ticker}'.")

    current_date = dates[0]
    current_row = by_date[current_date]
    # Pick the prior period by DATE, not by index. Index-based lookup silently
    # picks the wrong quarter for newly-listed names, after restated periods,
    # or across 53-week fiscal years. Target = current_date − 1 year; accept
    # the nearest available column within ±45 days, else leave priors empty
    # so Y/Y deltas surface as null instead of misleading numbers.
    try:
        current_dt = datetime.fromisoformat(current_date)
    except ValueError:
        current_dt = None
    prior_date: str | None = None
    prior_row: dict[str, float] = {}
    if current_dt is not None:
        target_dt = current_dt.replace(year=current_dt.year - 1) if current_dt.month != 2 or current_dt.day != 29 else current_dt.replace(year=current_dt.year - 1, day=28)
        best: tuple[int, str] | None = None  # (abs_days_off, date_str)
        for candidate in dates[1:]:
            try:
                cand_dt = datetime.fromisoformat(candidate)
            except ValueError:
                continue
            diff = abs((cand_dt - target_dt).days)
            if diff > 45:
                continue
            if best is None or diff < best[0]:
                best = (diff, candidate)
        if best is not None:
            prior_date = best[1]
            prior_row = by_date[prior_date]

    def _val(key: str, row: dict[str, float]) -> float | None:
        return _pick_income_value(row, key)

    cur = {k: _val(k, current_row) for k in _SANKEY_KEYS}
    prior = {k: _val(k, prior_row) for k in _SANKEY_KEYS}
    return _assemble_income_sankey(cur, prior, ticker=normalized, period=period,
                                   current_date=current_date, prior_date=prior_date)
