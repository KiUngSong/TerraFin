import logging
import re
from typing import Any

import pandas as pd
from bs4 import BeautifulSoup

from TerraFin.configuration import load_terrafin_config
from TerraFin.data.cache.policy import ttl_for

from .client import SECClient


log = logging.getLogger(__name__)

# Parsed-markdown cache (step 5, not migrated) still lives under this namespace.
SEC_FILINGS_CACHE_NAMESPACE = "sec_filings"

# Managed-cache namespaces for the index/CIK paths (step 4 migration).
SEC_CIK_NAMESPACE = "sec.cik"
SEC_SUBMISSIONS_NAMESPACE = "sec.submissions"
SEC_ACCESSION_INDEX_NAMESPACE = "sec.accession_index"
SEC_EXHIBIT_NAMESPACE = "sec.exhibit"
SEC_FILED_NAMESPACE = "sec.filed_statements"

_CIK_MAPPING_SOURCE = "sec.cik.mapping"
_CIK_MAPPING_KEY = "mapping"
_TICKER_TO_CIK_SOURCE = "sec.cik.ticker_to_cik"
_TICKER_TO_CIK_KEY = "ticker_to_cik"

CIK_URL = "https://www.sec.gov/files/company_tickers_exchange.json"
SEC_EDGAR_SETUP_EXAMPLE = "Set TERRAFIN_SEC_USER_AGENT='Your Org Name sec-contact@example.com'."


class SecEdgarError(RuntimeError):
    """Base error for SEC EDGAR access."""


class SecEdgarConfigurationError(SecEdgarError):
    """Raised when SEC EDGAR access is not configured."""


class SecEdgarUnavailableError(SecEdgarError):
    """Raised when SEC EDGAR cannot be reached."""


def sec_edgar_status_message() -> str:
    return "SEC EDGAR access is unavailable until `TERRAFIN_SEC_USER_AGENT` is configured. " + SEC_EDGAR_SETUP_EXAMPLE


def sec_edgar_is_configured() -> bool:
    try:
        _sec_user_agent()
        return True
    except SecEdgarConfigurationError:
        return False


def ensure_sec_edgar_configured() -> None:
    _ = _sec_user_agent()


def _sec_user_agent() -> str:
    """Read the required SEC EDGAR user agent from a single env var."""
    explicit = load_terrafin_config().sec_edgar.user_agent
    if explicit:
        return explicit
    raise SecEdgarConfigurationError(sec_edgar_status_message())


def create_sec_client(host_url: str = "data.sec.gov") -> SECClient:
    """Create a SEC client with an env-configurable user agent."""
    return SECClient(_sec_user_agent(), host_url)


def _failure(what: str, url: str, exc: Exception) -> SecEdgarUnavailableError:
    """Name the URL and the HTTP status. A 4xx is usually a wrong path; a timeout, 429 or 5xx is transient."""
    status = getattr(getattr(exc, "response", None), "status_code", None)
    detail = f"HTTP {status}" if status else type(exc).__name__
    if status is None or status == 429 or status >= 500:
        advice = "Retry later."
    else:
        advice = "Check the CIK, accession number and file name, then that `TERRAFIN_SEC_USER_AGENT` is set."
    return SecEdgarUnavailableError(f"{what} failed for {url} ({detail}). {advice}")


def _fetch_json(url: str, *, host_url: str = "data.sec.gov") -> dict[str, Any]:
    log.debug("SEC GET (json) %s", url)
    try:
        client = create_sec_client(host_url=host_url)
        response = client.get(url)
        response.raise_for_status()
        return response.json()
    except SecEdgarError:
        raise
    except Exception as exc:
        log.warning("SEC EDGAR JSON fetch failed for %s: %s", url, exc)
        raise _failure("SEC EDGAR request", url, exc) from exc


def _fetch_text(url: str, *, host_url: str = "www.sec.gov") -> str:
    log.debug("SEC GET (text) %s", url)
    try:
        client = create_sec_client(host_url=host_url)
        response = client.get(url)
        response.raise_for_status()
        return response.content.decode("utf-8")
    except SecEdgarError:
        raise
    except Exception as exc:
        log.warning("SEC EDGAR text fetch failed for %s: %s", url, exc)
        raise _failure("SEC EDGAR filing download", url, exc) from exc


# ── Managed-cache wiring ────────────────────────────────────────────────────


def _ensure_cik_mapping_registered() -> None:
    from TerraFin.data.cache.manager import CachePayloadSpec
    from TerraFin.data.cache.registry import get_cache_manager

    manager = get_cache_manager()
    manager.register_payload(
        CachePayloadSpec(
            source=_CIK_MAPPING_SOURCE,
            namespace=SEC_CIK_NAMESPACE,
            key=_CIK_MAPPING_KEY,
            ttl_seconds=ttl_for("sec.cik"),
            fetch_fn=lambda: _fetch_json(CIK_URL, host_url="www.sec.gov"),
        )
    )
    manager.register_payload(
        CachePayloadSpec(
            source=_TICKER_TO_CIK_SOURCE,
            namespace=SEC_CIK_NAMESPACE,
            key=_TICKER_TO_CIK_KEY,
            ttl_seconds=ttl_for("sec.cik"),
            fetch_fn=_build_ticker_to_cik_dict,
        )
    )


def _build_ticker_to_cik_dict() -> dict[str, Any]:
    cik_list = _try_cik_request()
    df = pd.DataFrame(cik_list["data"], columns=cik_list["fields"])
    return df.set_index("ticker")["cik"].to_dict()


def _submissions_source(cik: int) -> str:
    return f"sec.submissions.{cik}"


def _submissions_history_source(name: str) -> str:
    return f"sec.submissions.history.{name}"


def _ensure_submissions_registered(cik: int) -> None:
    from TerraFin.data.cache.manager import CachePayloadSpec
    from TerraFin.data.cache.registry import get_cache_manager

    url = f"https://data.sec.gov/submissions/CIK{str(cik).zfill(10)}.json"
    get_cache_manager().register_payload(
        CachePayloadSpec(
            source=_submissions_source(cik),
            namespace=SEC_SUBMISSIONS_NAMESPACE,
            key=str(cik),
            ttl_seconds=ttl_for("sec.submissions"),
            fetch_fn=lambda url=url: _fetch_json(url),
        )
    )


def _ensure_submissions_history_registered(name: str) -> None:
    from TerraFin.data.cache.manager import CachePayloadSpec
    from TerraFin.data.cache.registry import get_cache_manager

    url = f"https://data.sec.gov/submissions/{name}"
    get_cache_manager().register_payload(
        CachePayloadSpec(
            source=_submissions_history_source(name),
            namespace=SEC_SUBMISSIONS_NAMESPACE,
            key=f"history_{name}",
            ttl_seconds=ttl_for("sec.submissions.history"),
            fetch_fn=lambda url=url: _fetch_json(url),
        )
    )


def clear_sec_index_cache() -> None:
    """Clear all managed CIK + submissions payload sources and their on-disk dirs."""
    from TerraFin.data.cache.manager import CacheManager
    from TerraFin.data.cache.registry import get_cache_manager

    manager = get_cache_manager()
    for source in list(manager._payload_specs):
        if (
            source.startswith("sec.cik.")
            or source.startswith("sec.submissions.")
            or source.startswith("sec.accession_index.")
            or source.startswith("sec.exhibit.")
        ):
            manager.clear_payload(source)
    CacheManager.file_cache_clear(SEC_CIK_NAMESPACE)
    CacheManager.file_cache_clear(SEC_SUBMISSIONS_NAMESPACE)
    CacheManager.file_cache_clear(SEC_ACCESSION_INDEX_NAMESPACE)
    CacheManager.file_cache_clear(SEC_EXHIBIT_NAMESPACE)


def clear_sec_filings_cache() -> None:
    """Clear every SEC-filings cache: CIK map, submissions, parsed markdown, filed statements, fund holdings."""
    from TerraFin.data.cache.manager import CacheManager
    from TerraFin.data.cache.registry import get_cache_manager

    clear_sec_index_cache()
    manager = get_cache_manager()
    for source in list(manager._payload_specs):
        if source.startswith(("sec.parsed.", "sec.filed_statements.", "sec.fund_holdings.")):
            manager.clear_payload(source)
    CacheManager.file_cache_clear(SEC_FILINGS_CACHE_NAMESPACE)
    CacheManager.file_cache_clear(SEC_FILED_NAMESPACE)
    CacheManager.file_cache_clear("sec.fund_holdings")


# ── Public API ──────────────────────────────────────────────────────────────


def _try_cik_request() -> dict[str, Any]:
    """Fetch the SEC ticker→CIK mapping, persisted via the managed cache."""
    from TerraFin.data.cache.registry import get_cache_manager

    _ensure_cik_mapping_registered()
    result = get_cache_manager().get_payload(_CIK_MAPPING_SOURCE)
    return result.payload  # type: ignore[return-value]


def get_cik_mapping():
    """
    Get mapping of ticker symbols to CIK numbers from SEC.

    Returns:
        pd.DataFrame: DataFrame with company ticker and CIK information
    """
    cik_list = _try_cik_request()
    return pd.DataFrame(cik_list["data"], columns=cik_list["fields"])


def ticker_to_cik_dict() -> dict[Any, Any] | Any:
    """Get a dictionary mapping ticker symbols to CIK numbers (uncached)."""
    cik_df = get_cik_mapping()
    return cik_df.set_index("ticker")["cik"].to_dict()


def get_ticker_to_cik_dict_cached() -> dict[Any, Any]:
    """Ticker→CIK lookup served from the managed cache."""
    from TerraFin.data.cache.registry import get_cache_manager

    _ensure_cik_mapping_registered()
    return get_cache_manager().get_payload(_TICKER_TO_CIK_SOURCE).payload  # type: ignore[return-value]


ENTITY_SEARCH_URL = "https://efts.sec.gov/LATEST/search-index?keysTyped={query}"


def find_company(query: str) -> dict[str, Any] | None:
    """EDGAR's best match for a company name: `{"cik": int, "name": str}`, or None.

    This is EDGAR's own entity search, which also finds a company that has filed
    but has no ticker yet. It ranks by name match, so the caller should show the
    matched name rather than assume it is the company meant.
    """
    from urllib.parse import quote

    payload = _fetch_json(ENTITY_SEARCH_URL.format(query=quote(query.strip())), host_url="efts.sec.gov")
    hits = (payload.get("hits") or {}).get("hits") or []
    for hit in hits:
        try:
            cik = int(hit.get("_id") or "")
        except ValueError:
            continue
        return {"cik": cik, "name": str((hit.get("_source") or {}).get("entity") or "")}
    return None


def _block_to_df(block: dict, target_filing_form: list[str]) -> pd.DataFrame:
    df = pd.DataFrame(block)
    if df.empty or "form" not in df.columns:
        return df
    return df[df.form.isin(target_filing_form)]


# Registration statements, their amendments, and final prospectuses: the filings a
# company makes before and at its listing, when it has no 10-K or 10-Q yet.
REGISTRATION_FORMS = ("S-1", "S-1/A", "F-1", "F-1/A", "424B1", "424B4")


def get_company_filings(
    cik: int | None,
    include_8k: bool = False,
    include_history: bool = False,
    include_registration: bool = False,
    history_since: str | None = None,
) -> pd.DataFrame | None:
    """
    Get SEC filings (8-K, 10-K, 10-Q) for a company by CIK.

    Args:
        cik: Company CIK number
        include_8k: Whether to include 8-K filings (default: False)
        include_registration: Whether to include `REGISTRATION_FORMS` (default: False)
        include_history: If True, paginate through `filings.files` to include
            older filings beyond the 1000-entry `recent` block. Each extra file
            adds one HTTP call (or cache hit), so keep this off unless deep
            history is needed.
        history_since: With `include_history`, skip history files whose filings all end before
            this YYYY-MM-DD date.

    Returns:
        pd.DataFrame: DataFrame with filing information, ordered newest-first.

    Filing types:
        8-K: Report of unscheduled material events or corporate event
        10-K: Annual report
        10-Q: Quarterly report
    """
    if cik is None:
        return None

    from TerraFin.data.cache.registry import get_cache_manager

    target_filing_form = ["10-K", "10-Q"]
    if include_8k:
        target_filing_form.append("8-K")
    if include_registration:
        target_filing_form.extend(REGISTRATION_FORMS)

    _ensure_submissions_registered(cik)
    cik_metadata = get_cache_manager().get_payload(_submissions_source(cik)).payload
    if not isinstance(cik_metadata, dict):
        cik_metadata = {}

    filings_meta = cik_metadata.get("filings") or {}
    frames = [_block_to_df(filings_meta.get("recent") or {}, target_filing_form)]

    if include_history:
        for file_info in filings_meta.get("files") or []:
            name = file_info.get("name")
            if not name or (history_since and str(file_info.get("filingTo") or "9999") < history_since):
                continue
            _ensure_submissions_history_registered(name)
            try:
                history = get_cache_manager().get_payload(_submissions_history_source(name)).payload
            except SecEdgarError as exc:
                log.warning("Skipping historical submissions file %s: %s", name, exc)
                continue
            frames.append(_block_to_df(history, target_filing_form))

    non_empty = [f for f in frames if not f.empty]
    if not non_empty:
        return pd.DataFrame()
    return pd.concat(non_empty, ignore_index=True)


def download_filing(cik: int, accession_number: str, file_name: str) -> str:
    """
    Download SEC filing content.

    Raw HTML is not file-cached (filings can exceed 20 MB each). Callers that
    need durable caching should go through `get_sec_data` which caches the
    post-parse markdown via the shared `sec_filings` namespace.
    """
    # EDGAR paths use the accession number without dashes.
    url = (
        f"https://www.sec.gov/Archives/edgar/data/{str(cik).zfill(10)}/{accession_number.replace('-', '')}/{file_name}"
    )
    return _fetch_text(url)


# ── Accession-level file listing & exhibit fetch ────────────────────────────


def _accession_index_source(cik: int, accession_number: str) -> str:
    return f"sec.accession_index.{cik}.{accession_number}"


def _accession_index_url(cik: int, accession_number: str) -> str:
    """EDGAR per-accession index HTML page (carries the EX-99.x type column).

    Accepts either dashed (``0001045810-26-000051``) or undashed
    (``000104581026000051``) accession numbers; the path slicing below
    assumes the dash-stripped 18-char form, so normalize defensively
    matching how ``download_filing`` / ``download_exhibit`` callers
    already pre-strip dashes upstream.
    """
    accession_number = accession_number.replace("-", "")
    return (
        f"https://www.sec.gov/Archives/edgar/data/{str(cik).zfill(10)}/"
        f"{accession_number}/{accession_number[:10]}-{accession_number[10:12]}-{accession_number[12:]}"
        "-index.html"
    )


def _parse_accession_index_html(html: str) -> list[dict[str, str]]:
    """Extract the document-format file table from a per-accession index page.

    Returns one dict per row: ``{"seq", "description", "document", "type", "size"}``.
    The ``type`` column is what carries the EX-99.x classification — filenames
    themselves are issuer-chosen and often don't start with ``ex-99`` (e.g.
    NVDA uses ``q1fy27pr.htm`` for its EX-99.1 press release, AAPL uses
    ``a8-kex991q2202603282026.htm``).
    """
    soup = BeautifulSoup(html, "html.parser")
    table = soup.find("table", {"summary": "Document Format Files"})
    if table is None:
        return []
    rows: list[dict[str, str]] = []
    for tr in table.find_all("tr"):
        cells = tr.find_all("td")
        if len(cells) < 5:
            continue
        seq = cells[0].get_text(strip=True)
        description = cells[1].get_text(strip=True)
        # The Document cell holds an <a> whose text is the bare filename.
        anchor = cells[2].find("a")
        document = anchor.get_text(strip=True) if anchor is not None else cells[2].get_text(strip=True)
        type_ = cells[3].get_text(strip=True)
        size = cells[4].get_text(strip=True)
        # Skip the trailer row ("Complete submission text file") which has
        # an empty Seq and Type.
        if not document or not type_:
            continue
        rows.append(
            {
                "seq": seq,
                "description": description,
                "document": document,
                "type": type_,
                "size": size,
            }
        )
    return rows


def _ensure_accession_index_registered(cik: int, accession_number: str) -> str:
    from TerraFin.data.cache.manager import CachePayloadSpec
    from TerraFin.data.cache.registry import get_cache_manager

    source = _accession_index_source(cik, accession_number)
    url = _accession_index_url(cik, accession_number)
    get_cache_manager().register_payload(
        CachePayloadSpec(
            source=source,
            namespace=SEC_ACCESSION_INDEX_NAMESPACE,
            key=f"{cik}_{accession_number}",
            ttl_seconds=ttl_for("sec.accession_index"),
            fetch_fn=lambda url=url: _parse_accession_index_html(_fetch_text(url)),
        )
    )
    return source


def list_filing_files(cik: int, accession_number: str) -> list[dict[str, str]]:
    """List every file in an EDGAR accession with its EX-99.x type classification.

    File listings are immutable after the filing is accepted, so this is
    cached for `sec.accession_index` TTL.

    Returns a list of dicts: ``{"seq", "description", "document", "type", "size"}``.
    Use the ``type`` field (e.g. ``"EX-99.1"``) to filter for press-release
    exhibits — issuer filenames are arbitrary and don't reliably start with
    ``ex-99``.
    """
    from TerraFin.data.cache.registry import get_cache_manager

    source = _ensure_accession_index_registered(cik, accession_number)
    return list(get_cache_manager().get_payload(source).payload)  # type: ignore[arg-type]


def _exhibit_source(cik: int, accession_number: str, file_name: str) -> str:
    return f"sec.exhibit.{cik}.{accession_number}.{file_name}"


def _ensure_exhibit_registered(cik: int, accession_number: str, file_name: str) -> str:
    from TerraFin.data.cache.manager import CachePayloadSpec
    from TerraFin.data.cache.registry import get_cache_manager

    accession_number = accession_number.replace("-", "")
    source = _exhibit_source(cik, accession_number, file_name)
    url = f"https://www.sec.gov/Archives/edgar/data/{str(cik).zfill(10)}/{accession_number}/{file_name}"
    get_cache_manager().register_payload(
        CachePayloadSpec(
            source=source,
            namespace=SEC_EXHIBIT_NAMESPACE,
            key=f"{cik}_{accession_number}_{file_name}",
            ttl_seconds=ttl_for("sec.exhibit"),
            fetch_fn=lambda url=url: _fetch_text(url),
        )
    )
    return source


def download_exhibit(cik: int, accession_number: str, file_name: str) -> str:
    """Download an exhibit file (typically EX-99.x press release HTML).

    Cached in the shared file cache under ``sec.exhibit`` because exhibits
    are immutable once filed and tend to be re-fetched as part of the 8-K
    orchestration loop.
    """
    from TerraFin.data.cache.registry import get_cache_manager

    source = _ensure_exhibit_registered(cik, accession_number, file_name)
    return get_cache_manager().get_payload(source).payload  # type: ignore[return-value]


_EX99_TYPE_RE = re.compile(r"^EX-99(\.\d+)?$", re.IGNORECASE)


def filter_ex99_html_exhibits(files: list[dict[str, str]]) -> list[dict[str, str]]:
    """Return only EX-99.* entries whose document is an HTML file.

    PRs / earnings commentaries always render as `.htm`/`.html`. Non-HTML
    EX-99 entries (rare — PDFs, images) are skipped because the SEC HTML
    parser can't consume them.
    """
    selected: list[dict[str, str]] = []
    for row in files:
        type_ = (row.get("type") or "").strip()
        if not _EX99_TYPE_RE.match(type_):
            continue
        document = (row.get("document") or "").strip().lower()
        if not (document.endswith(".htm") or document.endswith(".html")):
            continue
        selected.append(row)
    return selected
