"""A US company's consolidated statements as filed, from a 10-Q's XBRL rendering pages.

FilingSummary.xml names the statement pages (R pages); a page row carries a label, an XBRL concept and one value per
period column. Each row's label and signs come from the printed 10-Q, since R pages carry XBRL labels. Income takes
the three-month column, balance the period end, and cash flow the year to date less the previous 10-Q's.
"""

import html
import re
from datetime import datetime
from typing import Any

from TerraFin.data.cache.policy import ttl_for

from ..filed import filed_payload
from .filing import SEC_FILED_NAMESPACE, download_filing, get_company_filings, get_ticker_to_cik_dict_cached


_SCALE = {"Thousands": 1e3, "Millions": 1e6, "Billions": 1e9}
# A combined statement's comprehensive income lines, which income leaves out.
_COMPREHENSIVE = re.compile(r":(\w*ComprehensiveIncome\w*|Oci\w*)$")
_FACT_TAG = re.compile(r"<ix:nonFraction\b([^>]*)>", re.I)
# Member headers that open another entity's statement (an L.P. filing with its parent), not a printed breakdown.
_OTHER_ENTITY = re.compile(r"defref_(?:dei_LegalEntityAxis|srt_ConsolidatedEntitiesAxis)=")


def _text(fragment: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", fragment)).split())


def _printed_text(fragment: str) -> str:
    """Text as printed: inline tags (an ix fact inside "$2") join without a space; line breaks and blocks split."""
    fragment = re.sub(r"<(br|/p|/div|/td)\b[^>]*>", " ", fragment, flags=re.I)
    return " ".join(html.unescape(re.sub(r"<[^>]+>", "", fragment)).split())


def _kind(name: str) -> str | None:
    """The statement a FilingSummary page name is, or None for one this module skips."""
    name = name.lower()
    if "parenthetical" in name or "equity" in name:
        return None
    if "cash flow" in name:
        return "cash_flow"
    if re.search(r"balance sheet|condition|financial position", name):
        return "balance"
    # A comprehensive income page is skipped; a combined operations and comprehensive income page is income.
    name = re.sub(r"comprehensive[\s/()]*((income|loss|earnings)[\s/()]*)+", "", name)
    return "income" if re.search(r"income|operations|earnings|loss", name) else None


def _statement_pages(cik: int, accession: str) -> dict[str, str]:
    """Statement -> R page file name; the first page of each kind in filed order."""
    summary = download_filing(cik, accession, "FilingSummary.xml")
    pages: dict[str, str] = {}
    for report in re.findall(r"<Report[^>]*>(.*?)</Report>", summary, re.S):
        if "<MenuCategory>Statements</MenuCategory>" not in report:
            continue
        kind = _kind(re.search(r"<ShortName>(.*?)</ShortName>", report, re.S).group(1))
        if kind:
            pages.setdefault(kind, re.search(r"<HtmlFileName>(.*?)</HtmlFileName>", report).group(1))
    return pages


def _number(cell: str) -> float | None:
    """A presented value; parentheses mean negative."""
    found = re.search(r"\d[\d,]*(\.\d+)?", cell)
    if not found:
        return None
    value = float(found.group().replace(",", ""))
    return -value if "(" in cell else value


def _date(cell: str) -> str | None:
    found = re.search(r"[A-Z][a-z]{2}\.? \d{1,2}, \d{4}", cell)
    if not found:
        return None
    return datetime.strptime(found.group().replace(".", ""), "%b %d, %Y").date().isoformat()


def _parse_page(page: str) -> dict:
    """Columns as (months or None, date) and rows with values scaled: money in millions, shares in shares."""
    report = page[: page.find("</table>")]
    header = re.findall(r"<tr>(.*?)</tr>", report[: report.find("<tr class=")], re.S)
    title = _text(re.search(r'<th class="tl"[^>]*>(.*?)</th>', header[0], re.S).group(1))
    money = re.search(r"\$ in (\w+)", title)
    shares = re.search(r"shares in (\w+)", title)
    money = _SCALE[money.group(1)] if money else 1
    shares = _SCALE[shares.group(1)] if shares else 1
    dates = [_date(_text(c)) for c in re.findall(r'<th class="th"[^>]*>(.*?)</th>', header[-1], re.S)]
    months: list[int | None] = [None] * len(dates)
    if len(header) > 1:
        months = [
            int(m.group(1)) if (m := re.search(r"(\d+) Months? Ended", _text(text))) else None
            for span, text in re.findall(r'<th class="th"(?: colspan="(\d+)")?[^>]*>(.*?)</th>', header[0], re.S)
            for _ in range(int(span or 1))
        ]
    meta = {
        ref: dict(re.findall(r"<strong> ([\w ]+):</strong></td>\s*<td[^>]*>([^<]*)</td>", body))
        for ref, body in re.findall(r'class="authRefData"[^>]*id="defref_([^"]+)">(.*?)</table>\s*</div>', page, re.S)
    }
    rows = []
    member = False
    for cls, row in re.findall(r'<tr class="([^"]*)">(.*?)</tr>', report, re.S):
        # An `rh` row opens a member's rows (a dimension); the consolidated rows come before the first one.
        if cls == "rh":
            if _OTHER_ENTITY.search(row):
                break
            member = True
            continue
        ref = re.search(r"defref_([^']+)'", row)
        if not ref:
            continue
        fields = meta[ref.group(1)]
        prefix = fields["Namespace Prefix"]
        data_type = fields["Data Type"].split(":")[-1].removesuffix("ItemType")
        unit, scale = {
            "monetary": (None, money / 1e6),
            "shares": ("shares", shares),
            "perShare": ("per_share", 1),
        }.get(data_type, (data_type, 1))
        cells = re.findall(r'<td class="(?:num|nump|text)"[^>]*>(.*?)</td>', row, re.S)
        concept = f"{prefix.rstrip('_')}:{fields['Name'][len(prefix) :]}"
        rows.append(
            {
                "label": _text(re.search(r'<td class="pl[^"]*"[^>]*>(.*?)</td>', row, re.S).group(1)),
                "concept": concept,
                "total": cls.endswith("u"),
                "unit": unit,
                "balance": concept if fields.get("Period Type") == "instant" else None,
                "values": [None if (v := _number(_text(c))) is None else v * scale for c in cells],
                "member": member,
            }
        )
    return {"columns": list(zip(months, dates)), "rows": rows}


def _table_facts(table: str) -> dict[str, list[tuple[float, bool, str, int, bool]]]:
    """Concept -> (size, printed negative, row label, row index, inside the label) for each fact in a printed table.

    A cell can carry two tags around one number, and a label can carry a fact ("778 million shares outstanding")."""
    facts: dict[str, list[tuple[float, bool, str, int, bool]]] = {}
    for index, row in enumerate(re.findall(r"<tr\b.*?</tr>", table, re.S | re.I)):
        first = re.search(r"<td\b.*?</td>", row, re.S | re.I)
        label = _printed_text(first.group()) if first else ""
        for tag in _FACT_TAG.finditer(row):
            name = re.search(r'name="([^"]+)"', tag.group(1))
            size = re.search(r"\d[\d,]*(\.\d+)?", _text(row[tag.end() : tag.end() + 400]))
            if not (name and size):
                continue
            before = _text(row[: tag.start()]).replace("$", "").rstrip()
            in_label = bool(first) and tag.start() < first.end()
            facts.setdefault(name.group(1), []).append(
                (float(size.group().replace(",", "")), before.endswith(("(", "-", "−")), label, index, in_label)
            )
    return facts


def _same_size(value: float, size: float) -> bool:
    # Money here is in millions and shares in shares; the document may print other scales.
    return any(abs(abs(value) - size * k) <= 1e-6 * abs(value) for k in (1, 1e-3, 1e3, 1e6))


def _printed_facts(page: dict, document: str) -> dict[str, list[tuple[float, bool, str, int, bool]]]:
    """The facts of the document's table for this statement: the one printing most of the page's consolidated values.

    A filing for a parent and its L.P. prints a table for each, sharing concepts but not values."""
    concepts = {row["concept"] for row in page["rows"]}
    tables = [
        t
        for t in re.findall(r"<table\b.*?</table>", document, re.S | re.I)
        if concepts & set(re.findall(r'name="([^"]+)"', t))
    ]
    if not tables:
        return {}
    consolidated = [row for row in page["rows"] if not row["member"]]

    def printed_values(facts: dict) -> int:
        return sum(
            any(_same_size(v, f[0]) for v in row["values"] if v for f in facts.get(row["concept"], []))
            for row in consolidated
        )

    return max((_table_facts(t) for t in tables), key=printed_values)


def _as_printed(page: dict, document: str) -> None:
    """Keep the rows the filed document prints, with its labels and signs, in its order, in place.

    R pages carry XBRL labels ("Basic (in dollars per share)" where the 10-Q prints "Basic") and can drop a negated
    label ("(gains) losses 46" shown as (46)). A row matching one printed line by concept and size takes that line's
    label and signs; a cell tagged twice gives one printed line, not two rows. A member's row is kept only when it is
    a printed line no consolidated row took; a row printed only inside a label is not a line."""
    printed = _printed_facts(page, document)
    claimed: set[int] = set()
    kept: list[tuple[dict, int | None]] = []
    # Consolidated rows first, so a member's row cannot take their printed lines.
    for row in sorted(page["rows"], key=lambda r: r["member"]):
        facts = [f for f in printed.get(row["concept"], []) if not (row["member"] and f[3] in claimed)]
        lines: dict[int, str] = {}
        in_labels = False
        for i, value in enumerate(row["values"]):
            if not value:
                continue
            found = [f for f in facts if _same_size(value, f[0])]
            in_labels |= any(f[4] for f in found)
            found = [f for f in found if not f[4]]
            lines |= {f[3]: f[2] for f in found}
            signs = {f[1] for f in found}
            if row["unit"] is None and len(signs) == 1 and signs.pop() != (value < 0):
                row["values"][i] = -value
        if not lines and (row["member"] or in_labels):
            continue
        labels = {label for label in lines.values() if label}
        if len(labels) == 1:
            row["label"] = labels.pop()
        if not row["member"]:
            claimed |= set(lines)
        kept.append((row, min(lines) if lines else None))
    rows = [row for row, _ in kept if not row["member"]]
    # A member's row goes before the first consolidated row printed below it.
    for row, at in sorted((k for k in kept if k[0]["member"]), key=lambda k: k[1]):
        below = next(
            (i for i, r in enumerate(rows) if (p := next(q for x, q in kept if x is r)) is not None and p > at),
            len(rows),
        )
        rows.insert(below, row)
    deduped: list[dict] = []
    for row in rows:
        if deduped and (deduped[-1]["label"], deduped[-1]["values"]) == (row["label"], row["values"]):
            continue
        deduped.append(row)
    page["rows"] = deduped


def _column(page: dict, period_end: str, months: int | None = None) -> int:
    for i, (m, d) in enumerate(page["columns"]):
        if d == period_end and (months is None or m == months):
            return i
    want = f"{months}-month column" if months else "column"
    hint = " A 10-K income quarter (annual less nine months) is not handled." if months == 3 else ""
    raise ValueError(f"No {want} ending {period_end} among {page['columns']}.{hint}")


def _lines(page: dict, col: int) -> list[dict]:
    """The rows with a value in one column; a section header has none."""
    return [
        {k: row[k] for k in ("label", "concept", "total", "unit", "balance")} | {"value": row["values"][col]}
        for row in page["rows"]
        if row["values"][col] is not None
    ]


def _printed_pages(cik: int, accession: str, document: str) -> dict[str, dict]:
    pages = {
        kind: _parse_page(download_filing(cik, accession, name))
        for kind, name in _statement_pages(cik, accession).items()
    }
    printed = download_filing(cik, accession, document)
    for page in pages.values():
        _as_printed(page, printed)
    return pages


def _extract(ticker: str, period_end: str) -> dict[str, Any]:
    cik = get_ticker_to_cik_dict_cached().get(ticker)
    if cik is None:
        raise LookupError(f"No SEC filer has ticker '{ticker}'. Check the ticker.")
    cik = int(cik)
    filings = get_company_filings(cik)
    found = filings[filings.reportDate == period_end] if len(filings) else filings
    if not len(found):
        raise LookupError(
            f"{ticker} has no 10-Q or 10-K for period end {period_end}. Pass a period end from sec_filings' reportDate."
        )
    filing = found.iloc[0]
    accession = filing.accessionNumber.replace("-", "")
    pages = _printed_pages(cik, accession, filing.primaryDocument)
    missing = {"income", "balance", "cash_flow"} - set(pages)
    if missing:
        raise ValueError(f"{ticker} {period_end}: the filing's XBRL pages have no {sorted(missing)} statement.")
    income = [
        line
        for line in _lines(pages["income"], _column(pages["income"], period_end, 3))
        if not _COMPREHENSIVE.search(line["concept"])
    ]
    col = _column(pages["cash_flow"], period_end)
    months = pages["cash_flow"]["columns"][col][0]
    if months is None:
        raise ValueError(f"{ticker} {period_end}: the cash flow does not state its months.")
    prior = None
    if months != 3:
        earlier = filings[(filings.form == "10-Q") & (filings.reportDate < period_end)]
        if not len(earlier):
            raise LookupError(
                f"{ticker} {period_end}: the cash flow is {months} months to date but no earlier 10-Q is listed."
            )
        previous = earlier.sort_values("reportDate").iloc[-1]
        prior_accession = previous.accessionNumber.replace("-", "")
        prior_page = _parse_page(
            download_filing(cik, prior_accession, _statement_pages(cik, prior_accession)["cash_flow"])
        )
        _as_printed(prior_page, download_filing(cik, prior_accession, previous.primaryDocument))
        prior = _lines(prior_page, _column(prior_page, previous.reportDate, months - 3))
    return filed_payload(
        ticker,
        period_end,
        "USD",
        {
            "url": f"https://www.sec.gov/Archives/edgar/data/{cik}/{accession}/{filing.primaryDocument}",
            "form": filing.form,
        },
        {
            "income": income,
            "balance": _lines(pages["balance"], _column(pages["balance"], period_end)),
            "cash_flow": _lines(pages["cash_flow"], col),
        },
        prior,
    )


def get_sec_filed_statements(ticker: str, period_end: str) -> dict[str, Any]:
    """A 10-Q's income, balance and cash flow statements as filed, money in millions; a 10-K raises."""
    from TerraFin.data.cache.manager import CachePayloadSpec
    from TerraFin.data.cache.registry import get_cache_manager

    ticker = ticker.strip().upper()
    source = f"sec.filed_statements.{ticker}.{period_end}"
    manager = get_cache_manager()
    manager.register_payload(
        CachePayloadSpec(
            source=source,
            namespace=SEC_FILED_NAMESPACE,
            key=f"{ticker}_{period_end}",
            ttl_seconds=ttl_for("sec.filed_statements"),
            fetch_fn=lambda: _extract(ticker, period_end),
        )
    )
    return manager.get_payload(source).payload  # type: ignore[return-value]
