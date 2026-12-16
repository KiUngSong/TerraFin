import io
import json
import zipfile

import pytest

from TerraFin.data.cache import manager as cache_manager
from TerraFin.data.providers.corporate.filings import dart
from TerraFin.data.providers.corporate.filings.dart import filing


CORP_XML = """<?xml version="1.0" encoding="UTF-8"?>
<result>
<list><corp_code>00126380</corp_code><corp_name>삼성전자</corp_name><stock_code>005930</stock_code></list>
<list><corp_code>00164779</corp_code><corp_name>에스케이하이닉스</corp_name><stock_code>000660</stock_code></list>
<list><corp_code>00999999</corp_code><corp_name>비상장회사</corp_name><stock_code> </stock_code></list>
</result>"""

REPORT_XML = """<?xml version="1.0" encoding="utf-8"?>
<DOCUMENT>
<DOCUMENT-NAME ACODE="11013">분기보고서</DOCUMENT-NAME>
<COMPANY-NAME AREGCIK="00126380">삼성전자주식회사</COMPANY-NAME>
<BODY>
<SECTION-1><TITLE ATOC="Y">II. 사업의 내용</TITLE>
<SECTION-2><TITLE ATOC="Y">1. 사업의 개요</TITLE><P>당사는 글로벌 전자 기업입니다.</P></SECTION-2>
</SECTION-1>
<SECTION-1><TITLE ATOC="Y">III. 재무에 관한 사항</TITLE>
<SECTION-2><TITLE ATOC="Y">2. 연결재무제표</TITLE>
<TABLE-GROUP><TITLE ATOC="Y">2-1. 연결 재무상태표</TITLE>
<TABLE><TBODY>
<TR><TH>과목</TH><TH>제 58 기 3분기말</TH></TR>
<TR><TD>자산총계</TD><TE>791,841,881</TE></TR>
</TBODY></TABLE>
</TABLE-GROUP>
</SECTION-2>
</SECTION-1>
</BODY>
</DOCUMENT>"""


def _zip(name: str, text: str) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(name, text.encode("utf-8"))
    return buffer.getvalue()


class _Response:
    def __init__(self, content: bytes, status_code: int = 200) -> None:
        self.content = content
        self.status_code = status_code


class _FakeSession:
    """Answers by endpoint name; records every request's params."""

    def __init__(self, routes: dict[str, bytes]) -> None:
        self.routes = routes
        self.calls: list[tuple[str, dict]] = []

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def get(self, url: str, params: dict, timeout: float) -> _Response:
        endpoint = url.rsplit("/", 1)[-1]
        self.calls.append((endpoint, dict(params)))
        return _Response(self.routes[endpoint])


@pytest.fixture(autouse=True)
def _isolated_cache(tmp_path, monkeypatch):
    monkeypatch.setattr(cache_manager, "_FILE_CACHE_DIR", tmp_path)
    monkeypatch.setenv("OPENDART_API", "test-key")
    monkeypatch.setattr(filing, "_corp_codes_refetched_at", float("-inf"))
    filing.clear_dart_filings_cache()
    yield
    filing.clear_dart_filings_cache()


@pytest.fixture
def session(monkeypatch):
    fake = _FakeSession({"corpCode.xml": _zip("CORPCODE.xml", CORP_XML)})
    monkeypatch.setattr(filing, "_session", lambda: fake)
    return fake


def test_missing_key_raises_configuration_error_naming_the_env_var(monkeypatch) -> None:
    monkeypatch.delenv("OPENDART_API", raising=False)
    monkeypatch.setenv("TERRAFIN_DISABLE_DOTENV", "1")

    assert dart.dart_is_configured() is False
    with pytest.raises(dart.DartConfigurationError, match="OPENDART_API"):
        dart.resolve_corp("005930")
    with pytest.raises(dart.DartConfigurationError, match="OPENDART_API"):
        dart.get_dart_document("20261116001482")


def test_resolves_stock_codes_and_corp_codes_from_the_corp_code_zip(session, monkeypatch) -> None:
    assert dart.resolve_corp("005930") == {"corp_code": "00126380", "corp_name": "삼성전자", "stock_code": "005930"}
    assert dart.resolve_corp("000660.KS")["corp_code"] == "00164779"
    assert dart.resolve_corp("00126380")["stock_code"] == "005930"
    assert dart.resolve_corp("00999999") == {"corp_code": "00999999", "corp_name": "", "stock_code": ""}
    # An unknown stock code fetches the map again, at most once an hour, in case the company just listed.
    with pytest.raises(LookupError):
        dart.resolve_corp("123456")
    with pytest.raises(LookupError):
        dart.resolve_corp("654321")
    with pytest.raises(ValueError):
        dart.resolve_corp("AAPL")
    assert [endpoint for endpoint, _ in session.calls] == ["corpCode.xml", "corpCode.xml"]
    assert session.calls[0][1]["crtfc_key"] == "test-key"


def test_filing_list_is_parsed_newest_first_with_viewer_links(session) -> None:
    session.routes["list.json"] = json.dumps(
        {
            "status": "000",
            "message": "정상",
            "total_page": 1,
            "list": [
                {"rcept_no": "20260814003699", "report_nm": "반기보고서 (2026.06)", "rcept_dt": "20260814"},
                {"rcept_no": "20261116001482", "report_nm": "분기보고서 (2026.09)", "rcept_dt": "20261116"},
            ],
        }
    ).encode()

    filings = dart.get_dart_filings("00126380", start_date="2026-01-01", end_date="2026-12-31")

    assert [f["rcept_no"] for f in filings] == ["20261116001482", "20260814003699"]
    assert filings[0]["url"] == "https://dart.fss.or.kr/dsaf001/main.do?rcpNo=20261116001482"
    params = session.calls[-1][1]
    assert (params["bgn_de"], params["end_de"], params["pblntf_ty"]) == ("20260101", "20261231", "A")


def test_no_data_status_is_an_empty_list(session) -> None:
    session.routes["list.json"] = json.dumps({"status": "013", "message": "조회된 데이타가 없습니다."}).encode()

    assert dart.get_dart_filings("00126380", start_date="2026-01-01", end_date="2026-01-31") == []


def test_other_status_raises_naming_status_and_message(session) -> None:
    session.routes["list.json"] = json.dumps({"status": "020", "message": "요청 제한을 초과하였습니다."}).encode()

    with pytest.raises(dart.DartUnavailableError, match="status 020: 요청 제한을 초과하였습니다") as excinfo:
        dart.get_dart_filings("00126380", start_date="2026-02-01", end_date="2026-02-28")
    assert "test-key" not in str(excinfo.value)


def test_zip_endpoint_error_xml_raises_naming_status(session) -> None:
    session.routes["document.xml"] = (
        '<?xml version="1.0" encoding="UTF-8"?><result><status>010</status>'
        "<message>등록되지 않은 키입니다.</message></result>"
    ).encode()

    with pytest.raises(dart.DartUnavailableError, match="status 010.*OPENDART_API"):
        dart.get_dart_document("20261116001482")


def test_document_zip_becomes_markdown_with_a_section_toc(session) -> None:
    session.routes["document.xml"] = _zip("20261116001482.xml", REPORT_XML)

    document = dart.get_dart_document("20261116001482")

    assert "연결 재무상태표" in document["markdown"]
    assert "| 자산총계 | 791,841,881 |" in document["markdown"]
    assert [(e["level"], e["text"]) for e in document["toc"]] == [
        (1, "분기보고서 (삼성전자주식회사)"),
        (2, "II. 사업의 내용"),
        (3, "1. 사업의 개요"),
        (2, "III. 재무에 관한 사항"),
        (3, "2. 연결재무제표"),
        (4, "2-1. 연결 재무상태표"),
    ]
    # The parsed text is cached: a second read does not download again.
    dart.get_dart_document("20261116001482")
    assert [endpoint for endpoint, _ in session.calls].count("document.xml") == 1


def test_statement_rows_keep_raw_amounts_as_integers(session) -> None:
    session.routes["fnlttSinglAcntAll.json"] = json.dumps(
        {
            "status": "000",
            "message": "정상",
            "list": [
                {
                    "rcept_no": "20261116001482",
                    "sj_div": "IS",
                    "account_id": "ifrs-full_Revenue",
                    "account_nm": "수익(매출액)",
                    "thstrm_amount": "195253209000000",
                    "thstrm_add_amount": "500626123000000",
                    "frmtrm_q_amount": "",
                },
                {
                    "sj_div": "CF",
                    "account_id": "ifrs-full_DividendsPaidClassifiedAsFinancingActivities",
                    "account_nm": "배당금의 지급",
                    "thstrm_amount": "7353547000000",
                },
            ],
        }
    ).encode()

    rows = dart.get_dart_statements("00126380", 2026, dart.resolve_report_code("q3"), "CFS")

    assert rows[0]["thstrm_amount"] == 195_253_209_000_000
    assert rows[0]["frmtrm_q_amount"] is None
    assert rows[1]["thstrm_amount"] == 7_353_547_000_000
    params = session.calls[-1][1]
    assert (params["bsns_year"], params["reprt_code"], params["fs_div"]) == ("2026", "11014", "CFS")
