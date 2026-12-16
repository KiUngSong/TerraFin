"""OpenDART access: corp codes, filing lists, filing documents and XBRL statements."""

import io
import json
import logging
import re
import time
import zipfile
from datetime import date, timedelta
from typing import Any

import requests
from defusedxml import ElementTree

from TerraFin.configuration import load_terrafin_config
from TerraFin.data.cache.policy import ttl_for


log = logging.getLogger(__name__)

API_BASE = "https://opendart.fss.or.kr/api"
VIEWER_URL = "https://dart.fss.or.kr/dsaf001/main.do?rcpNo={rcept_no}"
DART_SETUP_EXAMPLE = "Set OPENDART_API to your OpenDART API key (https://opendart.fss.or.kr)."

DART_CORP_CODE_NAMESPACE = "dart.corp_code"
DART_LIST_NAMESPACE = "dart.list"
DART_STATEMENTS_NAMESPACE = "dart.statements"
DART_PARSED_NAMESPACE = "dart.parsed"
DART_FILED_NAMESPACE = "dart.filed_statements"

_CORP_CODE_SOURCE = "dart.corp_code.listed"
_CORP_CODE_KEY = "listed"

STATUS_OK = "000"
STATUS_NO_DATA = "013"
_KEY_STATUSES = frozenset({"010", "011", "012", "901"})

# OpenDART report codes for fnlttSinglAcntAll.
REPORT_CODES = {"q1": "11013", "half": "11012", "q3": "11014", "annual": "11011"}
FS_DIVS = ("CFS", "OFS")
STATEMENT_DIVS = ("BS", "IS", "CIS", "CF", "SCE")
FILING_KINDS = tuple("ABCDEFGHIJ")

_STOCK_CODE_RE = re.compile(r"(\d{6})(?:\.(?:KS|KQ))?", re.IGNORECASE)
_CORP_CODE_RE = re.compile(r"\d{8}")
_RCEPT_NO_RE = re.compile(r"\d{14}")
_DATE_RE = re.compile(r"(\d{4})-?(\d{2})-?(\d{2})")

_RETRY_STATUSES = frozenset({408, 425, 429, 500, 502, 503, 504})
_ATTEMPTS = 3


class DartError(RuntimeError):
    """Base error for OpenDART access."""


class DartConfigurationError(DartError):
    """Raised when OpenDART access is not configured."""


class DartUnavailableError(DartError):
    """Raised when OpenDART cannot be reached or rejects the request."""


def dart_status_message() -> str:
    return "OpenDART access is unavailable until `OPENDART_API` is configured. " + DART_SETUP_EXAMPLE


def dart_is_configured() -> bool:
    try:
        _api_key()
        return True
    except DartConfigurationError:
        return False


def ensure_dart_configured() -> None:
    _ = _api_key()


def _api_key() -> str:
    key = load_terrafin_config().dart.api_key
    if key:
        return key
    raise DartConfigurationError(dart_status_message())


def _session() -> requests.Session:
    return requests.Session()


def _get(endpoint: str, params: dict[str, Any], *, timeout: float = 30.0) -> bytes:
    """GET an OpenDART endpoint. Errors name the endpoint, never the key.

    Retries here rather than through urllib3, whose retry warning logs the URL and so the key.
    """
    key = _api_key()
    log.debug("OpenDART GET %s %s", endpoint, params)
    failure = ""
    with _session() as session:
        for attempt in range(_ATTEMPTS):
            if attempt:
                time.sleep(0.5 * 2 ** (attempt - 1))
            try:
                response = session.get(f"{API_BASE}/{endpoint}", params={"crtfc_key": key, **params}, timeout=timeout)
            except requests.RequestException as exc:
                failure = f"request failed ({type(exc).__name__})"
                continue
            if response.status_code == 200:
                return response.content
            failure = f"returned HTTP {response.status_code}"
            if response.status_code not in _RETRY_STATUSES:
                break
    raise DartUnavailableError(f"OpenDART {endpoint} {failure}. Retry later.")


def _status_error(endpoint: str, status: str, message: str) -> DartUnavailableError:
    text = f"OpenDART {endpoint} returned status {status}: {message}."
    if status in _KEY_STATUSES:
        text += " Check that OPENDART_API holds a valid OpenDART key."
    elif status == "020":
        text += " Retry later."
    return DartUnavailableError(text)


def _get_json(endpoint: str, params: dict[str, Any]) -> dict[str, Any] | None:
    """The JSON body, or None for status 013 (no data)."""
    try:
        body = json.loads(_get(endpoint, params))
    except ValueError:
        raise DartUnavailableError(f"OpenDART {endpoint} returned a body that is not JSON.") from None
    status = str(body.get("status", ""))
    if status == STATUS_NO_DATA:
        return None
    if status != STATUS_OK:
        raise _status_error(endpoint, status, str(body.get("message", "")))
    return body


def _get_zip(endpoint: str, params: dict[str, Any]) -> zipfile.ZipFile | None:
    """The zip body, or None for status 013. OpenDART answers an error with XML instead of a zip."""
    content = _get(endpoint, params, timeout=120.0)
    if content[:2] == b"PK":
        try:
            return zipfile.ZipFile(io.BytesIO(content))
        except zipfile.BadZipFile:
            raise DartUnavailableError(f"OpenDART {endpoint} returned a broken zip.") from None
    try:
        root = ElementTree.fromstring(content)
        status = (root.findtext("status") or "").strip()
        message = (root.findtext("message") or "").strip()
    except Exception:
        status, message = "", "unrecognised response"
    if status == STATUS_NO_DATA:
        return None
    raise _status_error(endpoint, status or "?", message)


# ── Corp codes ──────────────────────────────────────────────────────────────


def _fetch_listed_corp_codes() -> dict[str, dict[str, str]]:
    """Stock code -> {corp_code, corp_name} for every listed company in CORPCODE.xml."""
    archive = _get_zip("corpCode.xml", {})
    if archive is None:
        raise DartUnavailableError("OpenDART corpCode.xml returned no data.")
    name = next((n for n in archive.namelist() if n.lower().endswith(".xml")), None)
    if name is None:
        raise DartUnavailableError("OpenDART corpCode.xml zip holds no XML file.")
    root = ElementTree.fromstring(archive.read(name))
    mapping: dict[str, dict[str, str]] = {}
    for item in root.iter("list"):
        stock_code = (item.findtext("stock_code") or "").strip()
        corp_code = (item.findtext("corp_code") or "").strip()
        if stock_code and corp_code:
            mapping[stock_code] = {"corp_code": corp_code, "corp_name": (item.findtext("corp_name") or "").strip()}
    return mapping


def _ensure_corp_codes_registered() -> None:
    from TerraFin.data.cache.manager import CachePayloadSpec
    from TerraFin.data.cache.registry import get_cache_manager

    get_cache_manager().register_payload(
        CachePayloadSpec(
            source=_CORP_CODE_SOURCE,
            namespace=DART_CORP_CODE_NAMESPACE,
            key=_CORP_CODE_KEY,
            ttl_seconds=ttl_for("dart.corp_code"),
            fetch_fn=_fetch_listed_corp_codes,
        )
    )


def listed_corp_codes() -> dict[str, dict[str, str]]:
    """Stock code -> {corp_code, corp_name}, served from the managed cache."""
    from TerraFin.data.cache.registry import get_cache_manager

    _ensure_corp_codes_registered()
    return get_cache_manager().get_payload(_CORP_CODE_SOURCE).payload  # type: ignore[return-value]


_CORP_CODE_RETRY_SECONDS = 3600
_corp_codes_refetched_at = float("-inf")


def _refetched_corp_codes() -> dict[str, dict[str, str]]:
    """The corp-code map fetched again, at most once an hour, so a newly listed company resolves before the TTL ends."""
    global _corp_codes_refetched_at
    from TerraFin.data.cache.registry import get_cache_manager

    if time.monotonic() - _corp_codes_refetched_at < _CORP_CODE_RETRY_SECONDS:
        return listed_corp_codes()
    _corp_codes_refetched_at = time.monotonic()
    _ensure_corp_codes_registered()
    return get_cache_manager().refresh_payload(_CORP_CODE_SOURCE).payload  # type: ignore[return-value]


def resolve_corp(ticker: str) -> dict[str, str]:
    """`{corp_code, corp_name, stock_code}` for a 6-digit stock code (`005930`, `005930.KS`) or an 8-digit corp code."""
    ensure_dart_configured()
    text = ticker.strip()
    if match := _STOCK_CODE_RE.fullmatch(text):
        stock_code = match.group(1)
        entry = listed_corp_codes().get(stock_code) or _refetched_corp_codes().get(stock_code)
        if entry is None:
            raise LookupError(f"No DART company is listed under stock code '{stock_code}'.")
        return {**entry, "stock_code": stock_code}
    if _CORP_CODE_RE.fullmatch(text):
        for stock_code, entry in listed_corp_codes().items():
            if entry["corp_code"] == text:
                return {**entry, "stock_code": stock_code}
        return {"corp_code": text, "corp_name": "", "stock_code": ""}
    raise ValueError(f"'{ticker}' is not a 6-digit KRX stock code (e.g. 005930) or an 8-digit DART corp code.")


def resolve_filing_corp(rcept_no: str, ticker: str) -> dict[str, str]:
    """`ticker`'s company, after checking that `rcept_no` is one of its DART filings; raises ValueError when not."""
    corp = resolve_corp(ticker)
    rcept_no = rcept_no.strip()
    if not _RCEPT_NO_RE.fullmatch(rcept_no):
        raise ValueError(f"'{rcept_no}' is not a 14-digit DART receipt number.")
    # A receipt number starts with its receipt date, so that day's filings settle whose it is.
    day = rcept_no[:8]
    listed = {f["rcept_no"] for f in get_dart_filings(corp["corp_code"], start_date=day, end_date=day, kind="")}
    # A cached list of today's filings can predate this one, so a miss asks OpenDART again.
    if rcept_no not in listed and rcept_no not in {
        str(row.get("rcept_no", "")) for row in _fetch_filings(corp["corp_code"], day, day, "")
    }:
        name = corp["corp_name"] or corp["corp_code"]
        raise ValueError(f"DART filing {rcept_no} is not a filing of {ticker} ({name}). Check the ticker or rcept_no.")
    return corp


# ── Filing list ─────────────────────────────────────────────────────────────


def _normalize_date(value: str | None, default: date) -> str:
    if not value:
        return default.strftime("%Y%m%d")
    match = _DATE_RE.fullmatch(value.strip())
    if match is None:
        raise ValueError(f"Date '{value}' must be YYYY-MM-DD or YYYYMMDD.")
    return "".join(match.groups())


def _fetch_filings(corp_code: str, bgn_de: str, end_de: str, kind: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    page = 1
    while True:
        params = {"corp_code": corp_code, "bgn_de": bgn_de, "end_de": end_de, "page_no": page, "page_count": 100}
        if kind:
            params["pblntf_ty"] = kind
        body = _get_json("list.json", params)
        if body is None:
            break
        rows.extend(body.get("list") or [])
        if page >= int(body.get("total_page") or 1) or page >= 10:
            break
        page += 1
    return rows


def get_dart_filings(
    corp_code: str,
    *,
    start_date: str | None = None,
    end_date: str | None = None,
    kind: str = "A",
) -> list[dict[str, Any]]:
    """Filings for a corp code, newest first: `rcept_no`, `report_nm`, `rcept_dt`, `flr_nm`, `rm`, `url`.

    `kind` is OpenDART's `pblntf_ty` (A periodic reports, B major events, ...); an empty
    string lists every kind. The range defaults to the year ending `end_date` (today).
    """
    from TerraFin.data.cache.manager import CachePayloadSpec
    from TerraFin.data.cache.registry import get_cache_manager

    kind = (kind or "").strip().upper()
    if kind and kind not in FILING_KINDS:
        raise ValueError(f"kind must be one of {', '.join(FILING_KINDS)} or empty, got '{kind}'.")
    if end_date and _normalize_date(end_date, date.today()) == date.today().strftime("%Y%m%d"):
        end_date = None  # Ending today is the rolling "latest" range.

    def dates() -> tuple[str, str]:
        end_de = _normalize_date(end_date, date.today())
        end_day = date(int(end_de[:4]), int(end_de[4:6]), int(end_de[6:]))
        return _normalize_date(start_date, end_day - timedelta(days=365)), end_de

    bgn_de, end_de = dates()
    # A range ending today is keyed "latest" and re-dated at each fetch, so it stays one refresh source, not one a day.
    span = f"{bgn_de}_{end_de}" if end_date else (f"{bgn_de}_latest" if start_date else "latest")
    source = f"dart.list.{corp_code}.{span}.{kind or 'all'}"
    manager = get_cache_manager()
    manager.register_payload(
        CachePayloadSpec(
            source=source,
            namespace=DART_LIST_NAMESPACE,
            key=f"{corp_code}_{span}_{kind or 'all'}",
            ttl_seconds=ttl_for("dart.list"),
            fetch_fn=lambda: _fetch_filings(corp_code, *dates(), kind),
        )
    )
    rows = manager.get_payload(source).payload
    filings = [
        {
            "rcept_no": str(row.get("rcept_no", "")),
            "report_nm": str(row.get("report_nm", "")).strip(),
            "rcept_dt": str(row.get("rcept_dt", "")),
            "flr_nm": str(row.get("flr_nm", "")),
            "rm": str(row.get("rm", "")),
            "url": VIEWER_URL.format(rcept_no=row.get("rcept_no", "")),
        }
        for row in rows  # type: ignore[union-attr]
    ]
    filings.sort(key=lambda f: f["rcept_no"], reverse=True)
    return filings


# ── Structured statements ───────────────────────────────────────────────────


def _amount(value: Any) -> int | float | None:
    text = str(value or "").replace(",", "").strip()
    if not text or text == "-":
        return None
    try:
        return int(text)
    except ValueError:
        try:
            return float(text)
        except ValueError:
            return None


_AMOUNT_FIELDS = (
    "thstrm_amount",
    "thstrm_add_amount",
    "frmtrm_amount",
    "frmtrm_q_amount",
    "frmtrm_add_amount",
    "bfefrmtrm_amount",
)
_TEXT_FIELDS = (
    "rcept_no",
    "sj_div",
    "sj_nm",
    "account_id",
    "account_nm",
    "account_detail",
    "thstrm_nm",
    "frmtrm_nm",
    "bfefrmtrm_nm",
    "ord",
    "currency",
)


def resolve_report_code(report: str) -> str:
    """`annual` / `half` / `q1` / `q3`, or an OpenDART reprt_code, as a reprt_code."""
    text = (report or "").strip().lower()
    if text in REPORT_CODES:
        return REPORT_CODES[text]
    if text in REPORT_CODES.values():
        return text
    raise ValueError(f"report must be one of {', '.join(REPORT_CODES)} or a code {', '.join(REPORT_CODES.values())}.")


def get_dart_statements(corp_code: str, year: int, report_code: str, fs_div: str = "CFS") -> list[dict[str, Any]]:
    """Every XBRL row of fnlttSinglAcntAll; amounts are ints in won, empty when OpenDART has no data."""
    from TerraFin.data.cache.manager import CachePayloadSpec
    from TerraFin.data.cache.registry import get_cache_manager

    fs_div = fs_div.strip().upper()
    if fs_div not in FS_DIVS:
        raise ValueError(f"fs_div must be CFS (consolidated) or OFS (separate), got '{fs_div}'.")

    def _fetch() -> list[dict[str, Any]]:
        body = _get_json(
            "fnlttSinglAcntAll.json",
            {"corp_code": corp_code, "bsns_year": str(year), "reprt_code": report_code, "fs_div": fs_div},
        )
        if body is None:
            return []
        rows = []
        for raw in body.get("list") or []:
            row: dict[str, Any] = {field: str(raw.get(field) or "") for field in _TEXT_FIELDS if field in raw}
            row.update({field: _amount(raw.get(field)) for field in _AMOUNT_FIELDS if field in raw})
            rows.append(row)
        return rows

    source = f"dart.statements.{corp_code}.{year}.{report_code}.{fs_div}"
    manager = get_cache_manager()
    manager.register_payload(
        CachePayloadSpec(
            source=source,
            namespace=DART_STATEMENTS_NAMESPACE,
            key=f"{corp_code}_{year}_{report_code}_{fs_div}",
            ttl_seconds=ttl_for("dart.statements"),
            fetch_fn=_fetch,
        )
    )
    return list(manager.get_payload(source).payload)  # type: ignore[arg-type]


# ── Filing document ─────────────────────────────────────────────────────────


def _decode(raw: bytes) -> str:
    for encoding in ("utf-8", "cp949"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def download_dart_document(rcept_no: str) -> list[tuple[str, str]]:
    """The report's XML files as `(name, text)`, the main report first."""
    rcept_no = rcept_no.strip()
    if not _RCEPT_NO_RE.fullmatch(rcept_no):
        raise ValueError(f"rcept_no must be the 14-digit DART receipt number, got '{rcept_no}'.")
    archive = _get_zip("document.xml", {"rcept_no": rcept_no})
    if archive is None:
        raise LookupError(f"OpenDART has no document for rcept_no {rcept_no}.")
    names = sorted(n for n in archive.namelist() if n.lower().endswith(".xml"))
    names.sort(key=lambda n: n != f"{rcept_no}.xml")
    return [(name, _decode(archive.read(name))) for name in names]


def clear_dart_filings_cache() -> None:
    """Clear every OpenDART cache: corp codes, filing lists, statements, parsed documents, filed statements."""
    from TerraFin.data.cache.manager import CacheManager
    from TerraFin.data.cache.registry import get_cache_manager

    manager = get_cache_manager()
    for source in list(manager._payload_specs):
        if source.startswith("dart."):
            manager.clear_payload(source)
    for namespace in (DART_CORP_CODE_NAMESPACE, DART_LIST_NAMESPACE, DART_STATEMENTS_NAMESPACE, DART_FILED_NAMESPACE):
        CacheManager.file_cache_clear(namespace)
