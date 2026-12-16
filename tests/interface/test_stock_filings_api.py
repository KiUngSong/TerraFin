import pandas as pd
import pytest
from fastapi import HTTPException

from TerraFin.interface.pages.stock import payloads


def _stub_filings_df() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "form": ["10-K", "10-Q", "10-Q/A", "8-K", "DEF 14A"],
            "accessionNumber": ["0000320193-25-000001", "0000320193-24-000010", "0000320193-24-000008", "0000320193-24-000007", "0000320193-24-000006"],
            "filingDate": ["2025-02-02", "2024-11-02", "2024-08-10", "2024-08-02", "2024-05-01"],
            "reportDate": ["2024-12-28", "2024-09-28", "2024-06-28", "2024-08-01", ""],
            "primaryDocument": ["aapl-20241228.htm", "aapl-20240928.htm", "aapl-20240628a.htm", "aapl-8k.htm", "def14a.htm"],
            "primaryDocDescription": ["10-K", "10-Q", "10-Q/A", "8-K", "DEF 14A"],
        }
    )


@pytest.fixture
def cik_mapping(monkeypatch):
    monkeypatch.setattr(payloads, "get_ticker_to_cik_dict_cached", lambda: {"AAPL": 320193})


def test_build_filings_list_payload_returns_filings_with_edgar_links(monkeypatch, cik_mapping) -> None:
    monkeypatch.setattr(payloads, "get_company_filings", lambda cik, include_8k=False, include_registration=False: _stub_filings_df())

    result = payloads.build_filings_list_payload("AAPL")

    assert result["ticker"] == "AAPL"
    assert result["cik"] == 320193
    assert len(result["filings"]) == 5
    # Newest-first ordering preserved.
    assert result["filings"][0]["filingDate"] == "2025-02-02"
    # documentUrl uses SEC's inline-XBRL viewer so the click opens the rendered
    # filing (styled, navigable) rather than the raw HTML. indexUrl still points
    # at the directory for debugging / file-level access.
    first = result["filings"][0]
    assert first["indexUrl"] == "https://www.sec.gov/Archives/edgar/data/0000320193/000032019325000001/"
    assert first["documentUrl"] == (
        "https://www.sec.gov/ix?doc=/Archives/edgar/data/0000320193/000032019325000001/aapl-20241228.htm"
    )


def test_build_filings_list_payload_prioritizes_forms_for_frontend_dropdown(monkeypatch, cik_mapping) -> None:
    monkeypatch.setattr(payloads, "get_company_filings", lambda cik, include_8k=False, include_registration=False: _stub_filings_df())

    result = payloads.build_filings_list_payload("AAPL")

    # Frontend dropdown gets 10-K first, 10-Q next, amendments grouped with parent
    # priority, other forms at the end. Amendment appears after its parent form.
    assert result["forms"][:4] == ["10-K", "10-Q", "10-Q/A", "8-K"]
    assert "DEF 14A" in result["forms"]


def test_build_filings_list_payload_surfaces_latestByForm_even_when_buried(monkeypatch, cik_mapping) -> None:
    """Agents otherwise scan the flat list and give up when 8-Ks cluster on top.
    Verify `latestByForm` offers a direct lookup regardless of chronological order."""
    import pandas as pd

    # 8-Ks cluster on top in chronological order — 10-K is position 2, 10-Q position 3.
    eight_k_heavy = pd.DataFrame(
        {
            "form": ["8-K", "8-K", "10-K", "8-K", "10-Q"],
            "accessionNumber": ["a1", "a2", "a3", "a4", "a5"],
            "filingDate": ["2026-04-10", "2026-04-02", "2026-02-05", "2026-02-04", "2025-10-30"],
            "reportDate": ["2026-04-07", "2026-03-30", "2025-12-31", "2026-02-04", "2025-09-30"],
            "primaryDocument": ["a1.htm", "a2.htm", "a3.htm", "a4.htm", "a5.htm"],
            "primaryDocDescription": ["8-K", "8-K", "10-K", "8-K", "10-Q"],
        }
    )
    monkeypatch.setattr(payloads, "get_company_filings", lambda cik, include_8k=False, include_registration=False: eight_k_heavy)

    result = payloads.build_filings_list_payload("AAPL")

    latest = result["latestByForm"]
    assert latest["10-K"]["accession"] == "a3"
    assert latest["10-K"]["primaryDocument"] == "a3.htm"
    assert latest["10-Q"]["accession"] == "a5"
    assert latest["8-K"]["accession"] == "a1", "latestByForm must pick the newest 8-K (a1), not some other one"


def test_build_filings_list_payload_raises_for_unknown_ticker(monkeypatch) -> None:
    monkeypatch.setattr(payloads, "get_ticker_to_cik_dict_cached", lambda: {})

    with pytest.raises(HTTPException) as exc:
        payloads.build_filings_list_payload("BOGUS")
    assert exc.value.status_code == 404


def test_build_filings_list_payload_handles_empty_upstream(monkeypatch, cik_mapping) -> None:
    monkeypatch.setattr(payloads, "get_company_filings", lambda cik, include_8k=False, include_registration=False: pd.DataFrame())

    result = payloads.build_filings_list_payload("AAPL")
    assert result["filings"] == []
    assert result["forms"] == []


def test_build_filing_document_payload_returns_markdown_and_camelcase_toc(monkeypatch, cik_mapping) -> None:
    fake_md = "## PART I\n\nbody\n\n## PART II\n"
    monkeypatch.setattr(
        payloads, "fetch_and_parse_filing",
        lambda cik, acc, doc, form, include_images: fake_md,
    )

    result = payloads.build_filing_document_payload(
        "AAPL",
        accession="0000320193-25-000001",
        primary_document="aapl-20241228.htm",
        form="10-K",
    )

    assert result["ticker"] == "AAPL"
    assert result["accession"] == "000032019325000001"
    assert result["markdown"] == fake_md
    assert result["charCount"] == len(fake_md)
    # Every TOC entry must expose camelCase keys consistent with the rest of the API.
    assert all({"level", "text", "lineIndex", "slug", "charCount"}.issubset(e) for e in result["toc"])
    assert [e["text"] for e in result["toc"]] == ["PART I", "PART II"]
    # documentUrl opens the iXBRL viewer, not the raw archive path.
    assert result["documentUrl"].startswith("https://www.sec.gov/ix?doc=/Archives/edgar/data/")
    assert result["documentUrl"].endswith("aapl-20241228.htm")


def test_build_filing_document_payload_requires_primary_document(monkeypatch, cik_mapping) -> None:
    with pytest.raises(HTTPException) as exc:
        payloads.build_filing_document_payload("AAPL", accession="0000320193-25-000001", primary_document="")
    assert exc.value.status_code == 400


def test_build_filing_document_payload_10q_sidebar_keeps_compact_level_2_toc(
    monkeypatch, cik_mapping
) -> None:
    """10-Q (and every non-8-K form) keeps the compact Part/Item-only
    sidebar — level-3 sub-titles must NOT leak into the TOC."""
    fake_md = (
        "## PART I\n\n"
        "### Item 1. Financial Statements\n\n"
        "body\n\n"
        "## PART II\n\n"
        "### Item 1A. Risk Factors\n"
    )
    monkeypatch.setattr(
        payloads, "fetch_and_parse_filing",
        lambda cik, acc, doc, form, include_images: fake_md,
    )

    result = payloads.build_filing_document_payload(
        "AAPL",
        accession="0000320193-25-000001",
        primary_document="aapl-20240928.htm",
        form="10-Q",
    )

    levels = [e["level"] for e in result["toc"]]
    assert levels == [2, 2], "10-Q sidebar must stop at level 2 (Part headings only)"


def test_build_filing_document_payload_8k_sidebar_promotes_exhibit_subheadings(
    monkeypatch, cik_mapping
) -> None:
    """8-K exhibit bodies (earnings PR / CFO commentary) carry their own
    level-3 structure (e.g. `### Q1 FY27 Summary`, `### CFO Commentary`).
    The 8-K branch must bump the sidebar TOC to ``max_level=3`` so those
    entries show up — otherwise the sidebar shows only the Item code
    scaffold and the substantive exhibit headings are invisible."""
    fake_md = (
        "## Item 2.02 Results of Operations\n\n"
        "body\n\n"
        "## Exhibit 99.1 — Press Release\n\n"
        "### Q1 FY27 Summary\n\n"
        "summary body\n\n"
        "### CFO Commentary\n\n"
        "commentary body\n"
    )
    monkeypatch.setattr(
        payloads, "fetch_and_parse_filing",
        lambda cik, acc, doc, form, include_images: fake_md,
    )

    result = payloads.build_filing_document_payload(
        "AAPL",
        accession="0000320193-24-000007",
        primary_document="aapl-8k.htm",
        form="8-K",
    )

    texts = [e["text"] for e in result["toc"]]
    # Level-2 entries still present.
    assert "Item 2.02 Results of Operations" in texts
    assert "Exhibit 99.1 — Press Release" in texts
    # And the level-3 exhibit-body subheadings now surface in the sidebar.
    assert "Q1 FY27 Summary" in texts
    assert "CFO Commentary" in texts


def test_build_filing_document_payload_8ka_amendment_also_promotes_subheadings(
    monkeypatch, cik_mapping
) -> None:
    """8-K/A amendments must get the same level-3 sidebar treatment as 8-K —
    strict form == "8-K" check would silently demote amendments to compact TOC."""
    fake_md = (
        "## Item 2.02 Results of Operations (Amended)\n\n"
        "## Exhibit 99.1 — Press Release\n\n"
        "### Q1 FY27 Revised Summary\n\n"
        "body\n"
    )
    monkeypatch.setattr(
        payloads, "fetch_and_parse_filing",
        lambda cik, acc, doc, form, include_images: fake_md,
    )

    result = payloads.build_filing_document_payload(
        "AAPL",
        accession="0000320193-24-000007",
        primary_document="aapl-8ka.htm",
        form="8-K/A",
    )

    texts = [e["text"] for e in result["toc"]]
    assert "Q1 FY27 Revised Summary" in texts, "8-K/A sidebar must promote level-3 like 8-K"


def test_build_filing_document_payload_propagates_unsupported_form_as_422(monkeypatch, cik_mapping) -> None:
    def bad_fetch(*_args, **_kwargs):
        raise ValueError("Filing form 'DEF 14A' not supported.")

    monkeypatch.setattr(payloads, "fetch_and_parse_filing", bad_fetch)

    with pytest.raises(HTTPException) as exc:
        payloads.build_filing_document_payload(
            "AAPL",
            accession="0000320193-25-000001",
            primary_document="def14a.htm",
            form="DEF 14A",
        )
    assert exc.value.status_code == 422


def test_dart_filings_list_names_each_report_without_correction_or_period(monkeypatch) -> None:
    monkeypatch.setattr(
        payloads.dart,
        "resolve_corp",
        lambda t: {"corp_code": "00126380", "corp_name": "삼성전자", "stock_code": "005930"},
    )
    rows = [
        {"rcept_no": "20261116001482", "report_nm": "분기보고서 (2026.09)", "rcept_dt": "20261116"},
        {"rcept_no": "20260320000001", "report_nm": "[기재정정]사업보고서 (2025.12)", "rcept_dt": "20260320"},
    ]
    monkeypatch.setattr(
        payloads.dart, "get_dart_filings", lambda corp_code, start_date=None, kind="A": rows if kind == "A" else []
    )

    result = payloads.build_dart_filings_list_payload("005930.ks")

    assert result["ticker"] == "005930.KS"
    assert result["reports"] == ["사업보고서", "분기보고서"]
    second = result["filings"][1]
    assert (second["report"], second["period"], second["filingDate"]) == ("사업보고서", "2025.12", "2026-03-20")
    assert second["documentUrl"] == "https://dart.fss.or.kr/dsaf001/main.do?rcpNo=20260320000001"


@pytest.mark.parametrize(
    "error", [payloads.DartConfigurationError("no key"), ValueError("not KRX"), LookupError("none")]
)
def test_dart_filings_list_is_404_when_the_card_should_hide(monkeypatch, error) -> None:
    def fail(ticker):
        raise error

    monkeypatch.setattr(payloads.dart, "resolve_corp", fail)
    with pytest.raises(HTTPException) as exc:
        payloads.build_dart_filings_list_payload("AAPL")
    assert exc.value.status_code == 404


def test_dart_filing_document_toc_stops_at_items_and_counts_their_subsections(monkeypatch) -> None:
    monkeypatch.setattr(
        payloads.dart, "resolve_corp", lambda t: {"corp_code": "00126380", "corp_name": "", "stock_code": "005930"}
    )
    monkeypatch.setattr(payloads.dart, "resolve_filing_corp", lambda r, t: {})
    markdown = (
        "# 분기보고서\n## III. 재무에 관한 사항\n### 2. 연결재무제표\n"
        "#### 2-1. 연결 재무상태표\nbody\n### 3. 주석\nnote"
    )
    monkeypatch.setattr(payloads.dart, "get_dart_markdown", lambda r: markdown)

    result = payloads.build_dart_filing_document_payload("005930", "20261116001482")

    assert [e["level"] for e in result["toc"]] == [1, 2, 3, 3]
    item = result["toc"][2]
    assert item["text"] == "2. 연결재무제표"
    assert item["charCount"] == len("#### 2-1. 연결 재무상태표\nbody\n")


def test_build_filings_list_payload_years_lists_every_filing_in_the_window(monkeypatch, cik_mapping) -> None:
    monkeypatch.setattr(
        payloads, "get_company_filings", lambda cik, include_8k=False, include_registration=False: _stub_filings_df()
    )
    monkeypatch.setattr(payloads, "_window_start", lambda years: "2024-08-01")

    result = payloads.build_filings_list_payload("AAPL", limit=10, years=3)

    assert [f["filingDate"] for f in result["filings"]] == ["2025-02-02", "2024-11-02", "2024-08-10", "2024-08-02"]


def test_build_filings_list_payload_reads_edgar_history_when_recent_block_ends_inside_window(
    monkeypatch, cik_mapping
) -> None:
    def filings(cik, include_8k=False, include_registration=False, include_history=False, history_since=None):
        assert history_since in (None, "2024-08-01")
        df = _stub_filings_df()
        return df if include_history else df[df.filingDate >= "2024-11-01"]

    monkeypatch.setattr(payloads, "get_company_filings", filings)
    monkeypatch.setattr(payloads, "_window_start", lambda years: "2024-08-01")

    result = payloads.build_filings_list_payload("AAPL", years=3)

    assert [f["filingDate"] for f in result["filings"]][-1] == "2024-08-02"
