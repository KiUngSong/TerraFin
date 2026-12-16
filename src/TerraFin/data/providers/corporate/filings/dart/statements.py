"""A Korean company's consolidated statements as filed, from its DART periodic report.

Labels, order and signs come from the report's own document. Concepts come from OpenDART's XBRL rows
(fnlttSinglAcntAll), joined to each filed line by label and absolute value. Income is the three-month column, balance
the period end, and cash flow the year to date less the previous report's.
"""

import html
import re
from typing import Any

from TerraFin.data.cache.policy import ttl_for

from ..filed import NOTE_REF, filed_payload, label_key
from .filing import (
    DART_FILED_NAMESPACE,
    REPORT_CODES,
    VIEWER_URL,
    download_dart_document,
    get_dart_filings,
    get_dart_statements,
    resolve_corp,
)


_REPORTS = {"03": "q1", "06": "half", "09": "q3"}
_PREVIOUS_END = {"06": "03-31", "09": "06-30"}
_FORMS = {"분기보고서": "Quarterly report", "반기보고서": "Half-year report", "사업보고서": "Annual report"}
_UNIT_WON = {"원": 1, "천원": 1_000, "백만원": 1_000_000, "십억원": 1_000_000_000}
_KINDS = {
    "재무상태표": "balance",
    "손익계산서": "income",
    "포괄손익계산서": "comprehensive",
    "현금흐름표": "cash_flow",
}
_POOLS = {"balance": ("BS",), "income": ("IS", "CIS"), "cash_flow": ("CF",)}
_NO_CONCEPT = "-표준계정코드 미사용-"
# IFRS and DART concepts that are totals wherever they appear in their statement.
_TOTALS = {
    "balance": {
        "ifrs-full_Assets",
        "ifrs-full_CurrentAssets",
        "ifrs-full_NoncurrentAssets",
        "ifrs-full_Liabilities",
        "ifrs-full_CurrentLiabilities",
        "ifrs-full_NoncurrentLiabilities",
        "ifrs-full_Equity",
        "ifrs-full_EquityAttributableToOwnersOfParent",
        "ifrs-full_EquityAndLiabilities",
    },
    "income": {
        "ifrs-full_GrossProfit",
        "dart_OperatingIncomeLoss",
        "ifrs-full_ProfitLossBeforeTax",
        "ifrs-full_ProfitLossFromContinuingOperations",
        "ifrs-full_ProfitLoss",
    },
    "cash_flow": {
        "ifrs-full_CashFlowsFromUsedInOperatingActivities",
        "ifrs-full_CashFlowsFromUsedInInvestingActivities",
        "ifrs-full_CashFlowsFromUsedInFinancingActivities",
        "ifrs-full_IncreaseDecreaseInCashAndCashEquivalents",
        "ifrs-full_IncreaseDecreaseInCashAndCashEquivalentsBeforeEffectOfExchangeRateChanges",
        "dart_CashAndCashEquivalentsAtEndOfPeriodCf",
    },
}
# Cash balances in the cash flow statement are stocks: the first is the opening balance, the last the closing one.
_CASH_BALANCES = {
    "dart_CashAndCashEquivalentsAtBeginningOfPeriodCf",
    "dart_CashAndCashEquivalentsAtEndOfPeriodCf",
    "ifrs-full_CashAndCashEquivalents",
}
_PER_SHARE_UNIT = re.compile(r"\s*\(단위\s*:\s*원\)")
_SECTION_TITLE = re.compile(r"[\d.\s]*연결\s*재무제표")
_INDENT = " 　\xa0"


def _text(cell: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", cell)).strip("\r\n\t ")


def _number(cell: str) -> float | None:
    """A filed amount: parentheses are negative, a dash is zero, a blank is none."""
    cell = cell.strip(_INDENT)
    if cell in {"-", "−"}:
        return 0
    match = re.fullmatch(r"(\()?\s*(-)?([\d,]+(?:\.\d+)?)\s*(\))?", cell)
    if not match:
        return None
    value = float(match.group(3).replace(",", ""))
    return -value if match.group(1) or match.group(2) else value


# The report each quarter end needs, for a fiscal year ending in December.
_EXPECTED_FORM = {"03": "분기보고서", "06": "반기보고서", "09": "분기보고서"}


def _report_filing(corp_code: str, period_end: str) -> dict[str, str]:
    """The newest periodic report (a correction included) for a period end, with its English form name."""
    month = f"({period_end[:4]}.{period_end[5:7]})"
    expected = _EXPECTED_FORM[period_end[5:7]]
    other = None
    for filing in get_dart_filings(corp_code, start_date=period_end, kind="A"):
        # An attachment-only correction may not carry the statements.
        if filing["report_nm"].startswith("[첨부"):
            continue
        name = re.sub(r"^\[[^\]]*\]\s*", "", filing["report_nm"]).split("(")[0].strip()
        if month in filing["report_nm"] and name == expected:
            return {"rcept_no": filing["rcept_no"], "form": _FORMS[name]}
        if month in filing["report_nm"] and name in _FORMS:
            other = name
    if other:
        raise ValueError(
            f"DART corp {corp_code} filed a {other} for {period_end}, not a {expected}: only fiscal years "
            "ending in December are supported."
        )
    raise LookupError(f"DART corp {corp_code} has no periodic report for {period_end} yet. Check the period end.")


def _tables(rcept_no: str) -> dict[str, tuple]:
    """The report's consolidated statement tables, each as (won per unit, header rows, body rows)."""
    document = download_dart_document(rcept_no)[0][1]
    section = None
    for opening in re.finditer(r"<SECTION-(\d)[^>]*>\s*<TITLE[^>]*>(.*?)</TITLE>", document, re.S):
        if _SECTION_TITLE.fullmatch(_text(opening.group(2))):
            section = document[opening.end() : document.find(f"</SECTION-{opening.group(1)}>", opening.end())]
            break
    if section is None:
        raise ValueError(f"DART report {rcept_no} has no 연결재무제표 (consolidated statements) section.")
    tables: dict[str, tuple] = {}
    kind, unit = None, None
    for attrs, body in re.findall(r"<TABLE((?:\s[^>]*)?)>(.*?)</TABLE>", section, re.S):
        rows = [
            [(tag, _text(cell)) for tag, cell in re.findall(r"<(T[DHEU])\b[^>]*>(.*?)</\1>", tr, re.S)]
            for tr in re.findall(r"<TR\b[^>]*>(.*?)</TR>", body, re.S)
        ]
        # A borderless table titles the statement and states its unit; the bordered table after it holds the lines.
        if re.search(r'BORDER="0"', attrs):
            name = re.fullmatch(r"연결\s*(\S+)", rows[0][0][1]) if rows and rows[0] else None
            kind = _KINDS.get(name.group(1)) if name else None
            units = [re.search(r"단위\s*:\s*(\S+?)\s*\)", c) for row in rows for _, c in row]
            unit = next((_UNIT_WON[u.group(1)] for u in units if u), None)
        elif kind and kind not in tables:
            header = [[c for _, c in row] for row in rows if row and row[0][0] == "TH"]
            lines = [[c for _, c in row] for row in rows if row and row[0][0] != "TH"]
            tables[kind] = (unit, header, lines)
            kind = None
    return tables


def _lines(kind: str, table: tuple, rows: list[dict]) -> list[dict]:
    """The filed lines of one statement, in order, each joined to its OpenDART row."""
    unit, header, body = table
    if unit is None:
        raise ValueError(f"The {kind} statement states no unit.")
    # Leading header cells without a digit (과목, 주석) are not periods; the first period is this one.
    first = header[0] if header else []
    column = next((i for i, cell in enumerate(first) if i and re.search(r"\d", cell)), 1)
    # Income shows each period as three-month and cumulative columns; take the first three-month one.
    sub = next((h for h in header if "3개월" in h), None)
    if kind == "income" and sub:
        column += sub.index("3개월")
    pool = [r for div in _POOLS[kind] for r in rows if r.get("sj_div") == div]
    used: set[int] = set()
    out = []
    filed = [r for r in body if any(_number(c) is not None for c in r[column:])]
    for i, row in enumerate(filed):
        raw = row[0]
        per_share = bool(_PER_SHARE_UNIT.search(raw))
        label = _PER_SHARE_UNIT.sub("", NOTE_REF.sub("", raw)).strip(_INDENT)
        value = (_number(row[column]) if column < len(row) else None) or 0
        target = abs(value) if per_share else abs(value) * unit
        tolerance = 1 if per_share else unit
        candidates = [
            r
            for r in pool
            if id(r) not in used
            and isinstance(r.get("thstrm_amount"), (int, float))
            and abs(abs(r["thstrm_amount"]) - target) < tolerance
        ]
        match = next((r for r in candidates if label_key(r["account_nm"]) == label_key(label)), None)
        if match is None and len(candidates) == 1 and value:
            match = candidates[0]
        concept = None
        if match:
            used.add(id(match))
            concept = match["account_id"] if match["account_id"] != _NO_CONCEPT else None
        per_share = per_share or "EarningsLossPerShare" in (concept or "")
        depth = len(raw) - len(raw.lstrip(_INDENT))
        following = filed[i + 1][0] if i + 1 < len(filed) else ""
        # A line whose next line sits deeper is the subtotal of the lines under it.
        parent = len(following) - len(following.lstrip(_INDENT)) > depth
        out.append(
            {
                "label": label,
                "concept": concept,
                "value": value if per_share else value * unit / 1_000_000,
                "total": parent or concept in _TOTALS.get(kind, ()),
                "unit": "per_share" if per_share else None,
                "balance": "cash" if concept in _CASH_BALANCES else None,
            }
        )
    return out


def _income_part(lines: list[dict]) -> list[dict]:
    """Drop the comprehensive-income part of a single statement: from the first comprehensive line after net income
    to total comprehensive income, and the attribution of comprehensive income after it.

    Lines between net income and that part (net income's attribution, adjusted-profit memos) stay, and so do profit
    lines above net income whose concepts name other comprehensive income (gains on FVOCI instruments)."""
    concepts = [line["concept"] or "" for line in lines]
    if "ifrs-full_ProfitLoss" not in concepts or "ifrs-full_ComprehensiveIncome" not in concepts:
        return [line for line, concept in zip(lines, concepts) if "ComprehensiveIncome" not in concept]
    profit, total = concepts.index("ifrs-full_ProfitLoss"), concepts.index("ifrs-full_ComprehensiveIncome")
    start = next((i for i in range(profit + 1, total) if "ComprehensiveIncome" in concepts[i]), total)
    return [
        line
        for i, line in enumerate(lines)
        if not (start <= i <= total or (i > total and "ComprehensiveIncome" in concepts[i]))
    ]


# The period a statement header names for each quarter end, for a fiscal year ending in December.
_PERIOD_MARK = {"03": "1분기", "06": "반기", "09": "3분기"}


def _statements(corp_code: str, rcept_no: str, period_end: str) -> dict[str, list[dict]]:
    tables = _tables(rcept_no)
    rows = get_dart_statements(corp_code, int(period_end[:4]), REPORT_CODES[_REPORTS[period_end[5:7]]])
    out = {}
    if "income" in tables:
        out["income"] = _lines("income", tables["income"], rows)
    elif "comprehensive" in tables:
        out["income"] = _income_part(_lines("income", tables["comprehensive"], rows))
    for kind in ("balance", "cash_flow"):
        if kind in tables:
            out[kind] = _lines(kind, tables[kind], rows)
    missing = {"income", "balance", "cash_flow"} - set(out)
    if missing:
        raise ValueError(f"DART report {rcept_no}: no consolidated {sorted(missing)} table found.")
    # A March report of a June fiscal year is its third quarter: the header says so, the form does not.
    header = " ".join(cell for table in tables.values() for row in table[1] for cell in row).replace(" ", "")
    mark = _PERIOD_MARK[period_end[5:7]]
    if not header:
        raise ValueError(
            f"DART report {rcept_no}: no statement header names a period, so the quarter cannot be confirmed."
        )
    if mark not in header:
        raise ValueError(
            f"DART report {rcept_no} does not cover {mark} of its fiscal year: only fiscal years ending in December "
            "are supported."
        )
    return out


def _extract(corp: dict[str, str], period_end: str) -> dict[str, Any]:
    month = period_end[5:7]
    if month not in _REPORTS:
        raise ValueError(
            f"{period_end}: only quarter ends in March, June and September are supported; "
            "a fourth quarter needs the annual report less nine months."
        )
    filing = _report_filing(corp["corp_code"], period_end)
    statements = _statements(corp["corp_code"], filing["rcept_no"], period_end)
    prior = None
    if month in _PREVIOUS_END:
        previous_end = f"{period_end[:4]}-{_PREVIOUS_END[month]}"
        previous = _report_filing(corp["corp_code"], previous_end)
        prior = _statements(corp["corp_code"], previous["rcept_no"], previous_end)["cash_flow"]
    return filed_payload(
        corp["stock_code"] or corp["corp_code"],
        period_end,
        "KRW",
        {"url": VIEWER_URL.format(rcept_no=filing["rcept_no"]), "form": filing["form"]},
        statements,
        prior,
    )


def get_dart_filed_statements(ticker: str, period_end: str) -> dict[str, Any]:
    """A quarter's consolidated statements as filed in the company's DART report, money in millions of won."""
    from TerraFin.data.cache.manager import CachePayloadSpec
    from TerraFin.data.cache.registry import get_cache_manager

    corp = resolve_corp(ticker)
    source = f"dart.filed_statements.{corp['corp_code']}.{period_end}"
    manager = get_cache_manager()
    manager.register_payload(
        CachePayloadSpec(
            source=source,
            namespace=DART_FILED_NAMESPACE,
            key=f"{corp['corp_code']}_{period_end}",
            ttl_seconds=ttl_for("dart.filed_statements"),
            fetch_fn=lambda: _extract(corp, period_end),
        )
    )
    return manager.get_payload(source).payload  # type: ignore[return-value]
