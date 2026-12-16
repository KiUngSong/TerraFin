"""Statements as filed: the shared quarter rules, the SEC and DART extractions on stubbed filings, and the HTTP gate."""

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from TerraFin.data.cache import manager as cache_manager
from TerraFin.data.providers.corporate.filings import filed
from TerraFin.data.providers.corporate.filings.dart import filing as dart_filing
from TerraFin.data.providers.corporate.filings.dart import statements as dart_statements
from TerraFin.data.providers.corporate.filings.sec_edgar import filing as sec_filing
from TerraFin.data.providers.corporate.filings.sec_edgar import statements as sec_statements
from TerraFin.interface.server import create_app


@pytest.fixture(autouse=True)
def _isolated_cache(tmp_path, monkeypatch):
    monkeypatch.setattr(cache_manager, "_FILE_CACHE_DIR", tmp_path)
    sec_filing.clear_sec_filings_cache()
    dart_filing.clear_dart_filings_cache()
    yield
    sec_filing.clear_sec_filings_cache()
    dart_filing.clear_dart_filings_cache()


def _line(label, concept, value, total=False, balance=None):
    return {"label": label, "concept": concept, "value": value, "total": total, "unit": None, "balance": balance}


def test_quarter_is_this_year_to_date_less_the_previous_one() -> None:
    current = [
        _line("Cash, beginning", "Cash", 100, balance="Cash"),
        _line("Net income", "NetIncome", 30),
        _line("Capex", "Capex", -12),
        _line("Renamed line", "NewConcept", 5),
        _line("Cash, ending", "Cash", 145, balance="Cash"),
    ]
    prior = [
        _line("Cash, beginning", "Cash", 100, balance="Cash"),
        _line("Net income", "NetIncome", 14),
        _line("Capital expenditure", "Capex", -5),
        _line("Dropped line", "Dropped", -2),
        _line("Operating total", "Total", 7, total=True),
        _line("Cash, ending", "Cash", 120, balance="Cash"),
    ]

    lines, unmatched = filed.quarter_lines(current, prior)

    assert [(x["label"], x["value"]) for x in lines] == [
        ("Cash, beginning", 120),
        ("Net income", 16),
        ("Capex", -7),
        ("Renamed line", 5),
        ("Cash, ending", 145),
        ("Dropped line", 2),
    ]
    assert lines[-1]["previous_only"] is True
    assert unmatched == [{"label": "Renamed line", "concept": "NewConcept"}]
    assert current[0]["value"] == 100


def test_a_line_matches_a_prior_label_only_when_its_old_concept_is_gone() -> None:
    current = [_line("Other", "A", 10), _line("Other", "B", 4)]
    prior = [_line("Other", "Gone", 3), _line("Other", "B", 1)]

    lines, unmatched = filed.quarter_lines(current, prior)

    assert [x["value"] for x in lines] == [7, 3]
    assert unmatched == []


def test_period_end_must_be_a_date() -> None:
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        filed.get_filed_statements("NVDA", "Q2 2026")


# ── SEC ─────────────────────────────────────────────────────────────────────


def _summary() -> str:
    reports = [("R2.htm", "Consolidated Statements of Operations"), ("R3.htm", "Consolidated Balance Sheets")]
    reports += [("R4.htm", "Consolidated Statements of Cash Flows"), ("R5.htm", "Consolidated Statements of Equity")]
    return "".join(
        f"<Report><HtmlFileName>{name}</HtmlFileName><ShortName>{short}</ShortName>"
        "<MenuCategory>Statements</MenuCategory></Report>"
        for name, short in reports
    )


def _fact(concept: str, data_type: str, period: str) -> str:
    prefix, name = concept.split(":")
    return (
        f'<table class="authRefData" style="display: none;" id="defref_{prefix}_{name}"><tr><td><div><table>'
        f"<tr><td><strong> Name:</strong></td><td>{prefix}_{name}</td></tr>"
        f"<tr><td><strong> Namespace Prefix:</strong></td><td>{prefix}_</td></tr>"
        f"<tr><td><strong> Data Type:</strong></td><td>xbrli:{data_type}ItemType</td></tr>"
        f"<tr><td><strong> Period Type:</strong></td><td>{period}</td></tr>"
        "</table></div></td></tr></table>"
    )


def _r_page(title: str, groups: list[tuple[int, int]], dates: list[str], rows: list[tuple]) -> str:
    """An XBRL rendering page; a row is (class, concept, label, cells, data type, period type)."""
    head = f'<table class="report"><tr><th class="tl" rowspan="2"><div><strong>{title}</strong></div></th>'
    if groups:
        head += "".join(f'<th class="th" colspan="{span}">{m} Months Ended</th>' for m, span in groups) + "</tr><tr>"
    head += "".join(f'<th class="th"><div>{d}</div></th>' for d in dates) + "</tr>"
    body = "".join(
        f'<tr class="{cls}"><td class="pl"><a onclick="Show.showAR( this, \'defref_{concept.replace(":", "_")}\', '
        f'window );">{label}</a></td>' + "".join(f'<td class="nump">{c}<span></span></td>' for c in cells) + "</tr>"
        for cls, concept, label, cells, _, _ in rows
    )
    facts = "".join(_fact(concept, data_type, period) for _, concept, _, _, data_type, period in rows)
    return head + body + "</table>" + facts


def _printed(rows: list[tuple[str, str, str]]) -> str:
    """One printed statement table; a row is (label, concept, the cell text around the fact)."""
    return (
        "<table>"
        + "".join(
            f"<tr><td>{label}</td><td>{cell.replace('#', f'<ix:nonFraction name={chr(34)}{concept}{chr(34)}>')}"
            "</ix:nonFraction></td></tr>"
            for label, concept, cell in rows
        )
        + "</table>"
    )


_MONEY = "Consolidated Statements - USD ($) $ in Millions"
_Q2_FILES = {
    "FilingSummary.xml": _summary(),
    "R2.htm": _r_page(
        _MONEY,
        [(3, 2), (6, 2)],
        ["Jun. 30, 2026", "Jun. 30, 2025", "Jun. 30, 2026", "Jun. 30, 2025"],
        [
            ("re", "us-gaap:Revenues", "Revenue", ["$ 100", "$ 90", "$ 190", "$ 170"], "monetary", "duration"),
            (
                "ro",
                "us-gaap:OtherComprehensiveIncomeLossNetOfTax",
                "OCI",
                ["1", "1", "2", "2"],
                "monetary",
                "duration",
            ),
            (
                "re",
                "us-gaap:EarningsPerShareBasic",
                "Basic (in dollars per share)",
                ["$ 1.5", "1", "3", "2"],
                "perShare",
                "duration",
            ),
        ],
    ),
    "R3.htm": _r_page(
        _MONEY,
        [],
        ["Jun. 30, 2026", "Dec. 31, 2025"],
        [
            ("re", "us-gaap:CashAndCashEquivalentsAtCarryingValue", "Cash", ["$ 145", "$ 100"], "monetary", "instant"),
            ("reu", "us-gaap:Assets", "Total assets", ["$ 900", "$ 800"], "monetary", "instant"),
        ],
    ),
    "R4.htm": _r_page(
        _MONEY,
        [(6, 2)],
        ["Jun. 30, 2026", "Jun. 30, 2025"],
        [
            ("re", "us-gaap:NetIncomeLoss", "Net income", ["$ 30", "$ 20"], "monetary", "duration"),
            ("ro", "us-gaap:GainLossOnInvestments", "Gains on investments", ["(4)", "(1)"], "monetary", "duration"),
            ("re", "us-gaap:Cash", "Cash, beginning of period", ["100", "80"], "monetary", "instant"),
            ("ro", "us-gaap:Cash", "Cash, end of period", ["$ 145", "$ 90"], "monetary", "instant"),
        ],
    ),
    "q2.htm": _printed([("Basic", "us-gaap:EarningsPerShareBasic", "$#1.50")])
    + _printed(
        [
            ("Net income", "us-gaap:NetIncomeLoss", "$#30"),
            ("(Gains) losses on investments", "us-gaap:GainLossOnInvestments", "#4"),
        ]
    ),
}
_Q1_FILES = {
    "FilingSummary.xml": _summary(),
    "R4.htm": _r_page(
        _MONEY,
        [(3, 2)],
        ["Mar. 31, 2026", "Mar. 31, 2025"],
        [
            ("re", "us-gaap:NetIncomeLoss", "Net income", ["$ 14", "$ 9"], "monetary", "duration"),
            ("ro", "us-gaap:GainLossOnInvestments", "Gains on investments", ["(1)", "(1)"], "monetary", "duration"),
            (
                "re",
                "us-gaap:PaymentsForProceedsFromOtherInvestingActivities",
                "Other",
                ["(2)", "0"],
                "monetary",
                "duration",
            ),
            ("re", "us-gaap:Cash", "Cash, beginning of period", ["100", "80"], "monetary", "instant"),
            ("ro", "us-gaap:Cash", "Cash, end of period", ["$ 120", "$ 85"], "monetary", "instant"),
        ],
    ),
    "q1.htm": _printed(
        [
            ("Net income", "us-gaap:NetIncomeLoss", "$#14"),
            ("(Gains) losses on investments", "us-gaap:GainLossOnInvestments", "#1"),
        ]
    ),
}


@pytest.fixture
def sec_stubbed(monkeypatch):
    files = {"000000000126000002": _Q2_FILES, "000000000126000001": _Q1_FILES}
    filings = pd.DataFrame(
        [
            {
                "accessionNumber": "0000000001-26-000002",
                "reportDate": "2026-06-30",
                "form": "10-Q",
                "primaryDocument": "q2.htm",
            },
            {
                "accessionNumber": "0000000001-26-000001",
                "reportDate": "2026-03-31",
                "form": "10-Q",
                "primaryDocument": "q1.htm",
            },
        ]
    )
    monkeypatch.setattr(sec_statements, "get_ticker_to_cik_dict_cached", lambda: {"ACME": 1})
    monkeypatch.setattr(sec_statements, "get_company_filings", lambda cik: filings)
    monkeypatch.setattr(sec_statements, "download_filing", lambda cik, accession, name: files[accession][name])


def test_sec_statements_take_printed_labels_and_signs_and_derive_the_quarter(sec_stubbed) -> None:
    result = filed.get_filed_statements("acme", "2026-06-30")

    assert result["filing"] == {
        "url": "https://www.sec.gov/Archives/edgar/data/1/000000000126000002/q2.htm",
        "form": "10-Q",
    }
    assert result["statements"]["income"] == [
        {"label": "Revenue", "concept": "us-gaap:Revenues", "value": 100, "total": False},
        {
            "label": "Basic",
            "concept": "us-gaap:EarningsPerShareBasic",
            "value": 1.5,
            "total": False,
            "unit": "per_share",
        },
    ]
    assert [(x["label"], x["value"], x["total"]) for x in result["statements"]["balance"]] == [
        ("Cash", 145, False),
        ("Total assets", 900, True),
    ]
    assert [(x["label"], x["value"], x.get("previous_only")) for x in result["statements"]["cash_flow"]] == [
        ("Net income", 16, None),
        ("(Gains) losses on investments", 3, None),
        ("Cash, beginning of period", 120, None),
        ("Cash, end of period", 145, None),
        ("Other", 2, True),
    ]
    assert result["cash_flow_basis"] == filed.LATER_QUARTER
    assert result["unmatched_prior"] == []


def test_sec_period_end_without_a_filing_names_the_period(sec_stubbed) -> None:
    with pytest.raises(LookupError, match="2026-09-30"):
        filed.get_filed_statements("ACME", "2026-09-30")


# ── DART ────────────────────────────────────────────────────────────────────


def _statement(title: str, header: list[list[str]], rows: list[list[str]]) -> str:
    heads = "".join("<TR>" + "".join(f"<TH>{c}</TH>" for c in row) + "</TR>" for row in header)
    body = "".join("<TR>" + "".join(f"<TE>{c}</TE>" for c in row) + "</TR>" for row in rows)
    return (
        f'<TABLE-GROUP><TITLE ATOC="Y">{title}</TITLE>'
        f'<TABLE BORDER="0"><TBODY><TR><TE>{title.split(". ", 1)[1]}</TE></TR><TR><TE>(단위 : 백만원)</TE></TR></TBODY></TABLE>'
        f'<TABLE BORDER="1"><THEAD>{heads}</THEAD><TBODY>{body}</TBODY></TABLE></TABLE-GROUP>'
    )


def _report(period: str, income: list[list[str]], cash_flow: list[list[str]]) -> str:
    return (
        '<DOCUMENT><BODY><SECTION-1><TITLE ATOC="Y">III. 재무에 관한 사항</TITLE>'
        '<SECTION-2><TITLE ATOC="Y">2. 연결재무제표</TITLE>'
        + _statement(
            "2-1. 연결 재무상태표",
            [["　", f"제 58 기 {period}말", "제 57 기말"]],
            [["자산총계", "5,000"], ["　현금및현금성자산 (주3)", "1,200"]],
        )
        + _statement(
            "2-2. 연결 손익계산서",
            [["　", f"제 58 기 {period}", f"제 57 기 {period}"], ["3개월", "누적", "3개월", "누적"]],
            income,
        )
        + _statement("2-4. 연결 현금흐름표", [["　", f"제 58 기 {period}", f"제 57 기 {period}"]], cash_flow)
        + '</SECTION-2><SECTION-2><TITLE ATOC="Y">3. 연결재무제표 주석</TITLE></SECTION-2></SECTION-1></BODY></DOCUMENT>'
    )


def _row(div: str, concept: str, name: str, amount: int) -> dict:
    return {"sj_div": div, "account_id": concept, "account_nm": name, "thstrm_amount": amount}


_HALF = _report(
    "반기",
    [["매출액 (주27)", "1,000", "1,800", "900", "1,700"], ["기본주당이익 (단위 : 원)", "1,234", "2,000", "1", "2"]],
    [["영업활동현금흐름", "300"], ["　당기순이익", "300"], ["기초현금", "1,000"], ["기말현금", "1,200"]],
)
_Q1 = _report(
    "1분기",
    [["매출액", "800", "800", "700", "700"]],
    [
        ["영업활동현금흐름", "100"],
        ["　당기순이익", "100"],
        ["배당금의 지급", "(50)"],
        ["기초현금", "1,000"],
        ["기말현금", "1,050"],
    ],
)
_HALF_ROWS = [
    _row("BS", "ifrs-full_Assets", "자산총계", 5_000_000_000),
    _row("BS", "ifrs-full_CashAndCashEquivalents", "현금및현금성자산", 1_200_000_000),
    _row("IS", "ifrs-full_Revenue", "매출액", 1_000_000_000),
    _row("IS", "ifrs-full_BasicEarningsLossPerShare", "기본주당이익", 1_234),
    _row("CF", "ifrs-full_ProfitLoss", "당기순이익", 300_000_000),
    _row("CF", "ifrs-full_CashFlowsFromUsedInOperatingActivities", "영업활동현금흐름", 300_000_000),
    _row("CF", "dart_CashAndCashEquivalentsAtBeginningOfPeriodCf", "기초현금", 1_000_000_000),
    _row("CF", "dart_CashAndCashEquivalentsAtEndOfPeriodCf", "기말현금", 1_200_000_000),
]
_Q1_ROWS = [
    _row("CF", "ifrs-full_CashFlowsFromUsedInOperatingActivities", "영업활동현금흐름", 100_000_000),
    _row("CF", "ifrs-full_ProfitLoss", "당기순이익", 100_000_000),
    _row("CF", "ifrs-full_DividendsPaidClassifiedAsFinancingActivities", "배당금지급", 50_000_000),
    _row("CF", "dart_CashAndCashEquivalentsAtBeginningOfPeriodCf", "기초현금", 1_000_000_000),
    _row("CF", "dart_CashAndCashEquivalentsAtEndOfPeriodCf", "기말현금", 1_050_000_000),
]


@pytest.fixture
def dart_stubbed(monkeypatch):
    monkeypatch.setattr(
        dart_statements,
        "resolve_corp",
        lambda ticker: {"corp_code": "00126380", "corp_name": "삼성전자", "stock_code": "005930"},
    )
    monkeypatch.setattr(
        dart_statements,
        "get_dart_filings",
        lambda corp_code, **_: [
            {"rcept_no": "20260814000002", "report_nm": "[기재정정]반기보고서 (2026.06)"},
            {"rcept_no": "20260814000001", "report_nm": "반기보고서 (2026.06)"},
            {"rcept_no": "20260515000001", "report_nm": "분기보고서 (2026.03)"},
        ],
    )
    documents = {"20260814000002": _HALF, "20260515000001": _Q1}
    monkeypatch.setattr(
        dart_statements, "download_dart_document", lambda rcept_no: [("main.xml", documents[rcept_no])]
    )
    rows = {"11012": _HALF_ROWS, "11013": _Q1_ROWS}
    monkeypatch.setattr(dart_statements, "get_dart_statements", lambda corp_code, year, code: rows[code])


def test_dart_statements_join_concepts_by_label_and_derive_the_quarter(dart_stubbed) -> None:
    result = filed.get_filed_statements("005930", "2026-06-30")

    assert result["filing"] == {
        "url": "https://dart.fss.or.kr/dsaf001/main.do?rcpNo=20260814000002",
        "form": "Half-year report",
    }
    assert result["currency"] == "KRW"
    assert result["statements"]["income"] == [
        {"label": "매출액", "concept": "ifrs-full_Revenue", "value": 1000, "total": False},
        {
            "label": "기본주당이익",
            "concept": "ifrs-full_BasicEarningsLossPerShare",
            "value": 1234,
            "total": False,
            "unit": "per_share",
        },
    ]
    assert [(x["label"], x["concept"], x["total"]) for x in result["statements"]["balance"]] == [
        ("자산총계", "ifrs-full_Assets", True),
        ("현금및현금성자산", "ifrs-full_CashAndCashEquivalents", False),
    ]
    assert [
        (x["label"], x["value"], x["total"], x.get("previous_only")) for x in result["statements"]["cash_flow"]
    ] == [
        ("영업활동현금흐름", 200, True, None),
        ("당기순이익", 200, False, None),
        ("기초현금", 1050, False, None),
        ("기말현금", 1200, True, None),
        ("배당금의 지급", 50, False, True),
    ]
    assert result["unmatched_prior"] == []


def test_dart_fourth_quarter_is_refused(dart_stubbed) -> None:
    with pytest.raises(ValueError, match="annual report"):
        filed.get_filed_statements("005930", "2026-12-31")


def test_dart_period_column_skips_a_notes_column() -> None:
    header = [["과목", "주석", "제 10 기 3분기말", "제 9 기말"]]
    body = [["현금및현금성자산", "4,26", "1,000", "900"], ["재고자산", "", "3,000", "2,700"]]

    lines = dart_statements._lines("balance", (1_000_000, header, body), [])

    assert [(line["label"], line["value"]) for line in lines] == [("현금및현금성자산", 1000), ("재고자산", 3000)]


def test_dart_report_covering_another_quarter_of_its_fiscal_year_is_refused(dart_stubbed, monkeypatch) -> None:
    # A June fiscal year files its third quarter as a 분기보고서 dated March.
    monkeypatch.setattr(
        dart_statements, "download_dart_document", lambda rcept_no: [("main.xml", _report("3분기", [], []))]
    )

    with pytest.raises(ValueError, match="does not cover 1분기"):
        filed.get_filed_statements("005930", "2026-03-31")


def test_dart_report_of_the_wrong_form_for_the_month_is_refused(monkeypatch) -> None:
    filings = [{"rcept_no": "20261201000001", "report_nm": "사업보고서 (2026.09)"}]
    monkeypatch.setattr(dart_statements, "get_dart_filings", lambda *args, **kwargs: filings)

    with pytest.raises(ValueError, match="only fiscal years ending in December"):
        dart_statements._report_filing("00999999", "2026-09-30")


def test_route_returns_503_naming_the_env_var_for_a_korean_code_without_the_key(monkeypatch) -> None:
    monkeypatch.delenv("OPENDART_API", raising=False)
    monkeypatch.setenv("TERRAFIN_DISABLE_DOTENV", "1")

    response = TestClient(create_app()).get("/agent/api/filed-statements?ticker=005930&period_end=2026-09-30")

    assert response.status_code == 503
    error = response.json()["error"]
    assert error["code"] == "dart_not_configured"
    assert "OPENDART_API" in error["message"]


def test_route_serves_a_us_ticker_from_sec(sec_stubbed) -> None:
    response = TestClient(create_app()).get("/agent/api/filed-statements?ticker=ACME&period_end=2026-06-30")

    assert response.status_code == 200
    assert response.json()["statements"]["income"][0]["concept"] == "us-gaap:Revenues"
