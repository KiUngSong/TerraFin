"""The four DART capabilities: service composition and the HTTP gate when OPENDART_API is unset or rejected."""

import json

import pytest
from fastapi.testclient import TestClient

from TerraFin.agent.service import TerraFinAgentService
from TerraFin.data.cache import manager as cache_manager
from TerraFin.data.providers.corporate.filings import dart
from TerraFin.data.providers.corporate.filings.dart import filing
from TerraFin.data.providers.corporate.filings.dart.parser import parse_dart_xml
from TerraFin.interface.server import create_app


REPORT_XML = """<DOCUMENT><DOCUMENT-NAME>분기보고서</DOCUMENT-NAME><BODY>
<SECTION-1><TITLE ATOC="Y">III. 재무에 관한 사항</TITLE>
<SECTION-2><TITLE ATOC="Y">1. 요약재무정보</TITLE><P>요약 본문</P></SECTION-2>
<SECTION-2><TITLE ATOC="Y">2. 연결재무제표</TITLE>
<TABLE-GROUP><TITLE ATOC="Y">2-1. 연결 재무상태표</TITLE><P>재무상태표 본문</P></TABLE-GROUP>
<TABLE-GROUP><TITLE ATOC="Y">2-2. 연결 손익계산서</TITLE><P>손익 본문</P></TABLE-GROUP>
</SECTION-2>
</SECTION-1>
<SECTION-1><TITLE ATOC="Y">IV. 이사의 경영진단 및 분석의견</TITLE><P>경영진단 본문</P></SECTION-1>
</BODY></DOCUMENT>"""


@pytest.fixture
def stubbed(monkeypatch):
    markdown = parse_dart_xml(REPORT_XML)
    monkeypatch.setattr(dart, "get_dart_markdown", lambda rcept_no: markdown)
    monkeypatch.setattr(
        dart, "resolve_corp", lambda ticker: {"corp_code": "00126380", "corp_name": "삼성전자", "stock_code": "005930"}
    )
    monkeypatch.setattr(filing, "resolve_corp", dart.resolve_corp)
    monkeypatch.setattr(filing, "get_dart_filings", lambda corp_code, **_: [{"rcept_no": "20261116001482"}])


def test_section_by_title_includes_sub_sections_and_stops_at_the_next_peer(stubbed) -> None:
    result = TerraFinAgentService().dart_filing_section("20261116001482", "2. 연결재무제표")

    assert "재무상태표 본문" in result["markdown"]
    assert "손익 본문" in result["markdown"]
    assert "경영진단 본문" not in result["markdown"]
    assert result["section"] == "2-연결재무제표"


def test_section_lookup_ignores_spacing_and_takes_a_unique_partial_title(stubbed) -> None:
    service = TerraFinAgentService()

    assert service.dart_filing_section("20261116001482", "2-1.연결재무상태표")["markdown"] == "재무상태표 본문"
    assert service.dart_filing_section("20261116001482", "손익계산서")["sectionTitle"] == "2-2. 연결 손익계산서"


def test_missing_section_lists_every_title(stubbed) -> None:
    with pytest.raises(LookupError, match="2-1. 연결 재무상태표"):
        TerraFinAgentService().dart_filing_section("20261116001482", "현금흐름표")


def test_an_ambiguous_section_title_asks_for_a_slug(stubbed) -> None:
    with pytest.raises(LookupError, match="Retry with one of these slugs"):
        TerraFinAgentService().dart_filing_section("20261116001482", "재무")


def test_a_ticker_that_did_not_file_the_report_is_rejected(stubbed, monkeypatch) -> None:
    monkeypatch.setattr(filing, "get_dart_filings", lambda corp_code, **_: [{"rcept_no": "20261116000001"}])
    monkeypatch.setattr(filing, "_fetch_filings", lambda *args: [{"rcept_no": "20261116000002"}])

    with pytest.raises(ValueError, match="is not a filing of 005930"):
        TerraFinAgentService().dart_filing_document("20261116001482", ticker="005930")
    with pytest.raises(ValueError, match="is not a filing of 005930"):
        TerraFinAgentService().dart_filing_section("20261116001482", "손익계산서", ticker="005930")


def test_a_filing_missing_from_the_cached_list_is_checked_against_opendart(stubbed, monkeypatch) -> None:
    monkeypatch.setattr(filing, "get_dart_filings", lambda corp_code, **_: [])
    monkeypatch.setattr(filing, "_fetch_filings", lambda *args: [{"rcept_no": "20261116001482"}])

    assert (
        TerraFinAgentService().dart_filing_document("20261116001482", ticker="005930")["rceptNo"] == "20261116001482"
    )


def test_document_returns_the_toc_without_the_body(stubbed) -> None:
    result = TerraFinAgentService().dart_filing_document("20261116001482", ticker="005930")

    assert "markdown" not in result
    assert result["documentUrl"].endswith("rcpNo=20261116001482")
    assert "2-1. 연결 재무상태표" in [e["text"] for e in result["toc"]]


def test_filings_pick_the_latest_of_each_report_type(stubbed, monkeypatch) -> None:
    monkeypatch.setattr(
        dart,
        "get_dart_filings",
        lambda corp_code, **_: [
            {"rcept_no": "20261116001482", "report_nm": "분기보고서 (2026.09)"},
            {"rcept_no": "20260814003699", "report_nm": "반기보고서 (2026.06)"},
            {"rcept_no": "20261210000001", "report_nm": "[기재정정]분기보고서 (2026.03)"},
        ],
    )

    result = TerraFinAgentService().dart_filings("005930")

    assert result["corpCode"] == "00126380"
    assert result["latestByReport"]["분기보고서"]["rcept_no"] == "20261116001482"
    assert result["latestByReport"]["반기보고서"]["rcept_no"] == "20260814003699"


def test_statements_filter_by_statement(stubbed, monkeypatch) -> None:
    rows = [
        {"rcept_no": "20261116001482", "sj_div": "BS", "account_id": "ifrs-full_Assets", "thstrm_amount": 1},
        {"rcept_no": "20261116001482", "sj_div": "IS", "account_id": "ifrs-full_Revenue", "thstrm_amount": 2},
    ]
    monkeypatch.setattr(dart, "get_dart_statements", lambda *args: rows)

    result = TerraFinAgentService().dart_financial_statements("005930", 2026, report="q3", statement="is")

    assert result["reportCode"] == "11014"
    assert [row["account_id"] for row in result["rows"]] == ["ifrs-full_Revenue"]
    assert result["rceptNo"] == "20261116001482"


def test_routes_return_503_naming_the_env_var_when_the_key_is_missing(monkeypatch) -> None:
    monkeypatch.delenv("OPENDART_API", raising=False)
    monkeypatch.setenv("TERRAFIN_DISABLE_DOTENV", "1")
    client = TestClient(create_app())

    for path in (
        "/agent/api/dart-filings?ticker=005930",
        "/agent/api/dart-filing-document?rcept_no=20261116001482",
        "/agent/api/dart-filing-section?rcept_no=20261116001482&section=x",
        "/agent/api/dart-financial-statements?ticker=005930&year=2026",
    ):
        response = client.get(path)
        assert response.status_code == 503, path
        error = response.json()["error"]
        assert error["code"] == "dart_not_configured"
        assert "OPENDART_API" in error["message"]


def test_routes_return_503_asking_to_check_the_key_when_opendart_rejects_it(monkeypatch, tmp_path) -> None:
    class Rejecting:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def get(self, url, params, timeout):
            body = json.dumps({"status": "010", "message": "등록되지 않은 키입니다."}).encode()
            return type("Response", (), {"status_code": 200, "content": body})()

    monkeypatch.setenv("OPENDART_API", "rejected-key")
    monkeypatch.setenv("TERRAFIN_DISABLE_DOTENV", "1")
    monkeypatch.setattr(cache_manager, "_FILE_CACHE_DIR", tmp_path)
    monkeypatch.setattr(filing, "_session", Rejecting)
    monkeypatch.setattr(
        dart, "resolve_corp", lambda ticker: {"corp_code": "00126380", "corp_name": "삼성전자", "stock_code": "005930"}
    )
    filing.clear_dart_filings_cache()
    client = TestClient(create_app())

    response = client.get("/agent/api/dart-filings?ticker=005930&start_date=2026-01-01&end_date=2026-01-31")

    filing.clear_dart_filings_cache()
    assert response.status_code == 503
    error = response.json()["error"]
    assert error["code"] == "dart_unavailable"
    assert "OPENDART_API" in error["message"]
    assert "rejected-key" not in response.text
