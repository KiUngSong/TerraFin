"""OpenDART (Korean DART filings): filing lists, parsed documents and XBRL statements."""

from typing import Any

from TerraFin.data.cache.policy import ttl_for

from ..sec_edgar.parser import build_toc
from .filing import (
    DART_PARSED_NAMESPACE,
    STATEMENT_DIVS,
    VIEWER_URL,
    DartConfigurationError,
    DartError,
    DartUnavailableError,
    clear_dart_filings_cache,
    dart_is_configured,
    dart_status_message,
    download_dart_document,
    ensure_dart_configured,
    get_dart_filings,
    get_dart_statements,
    resolve_corp,
    resolve_filing_corp,
    resolve_report_code,
)
from .parser import parse_dart_document, parse_dart_xml


def _parsed_source(rcept_no: str) -> str:
    return f"dart.parsed.{rcept_no}"


def get_dart_markdown(rcept_no: str) -> str:
    """The whole report (main document plus attachments) as markdown, cached like parsed SEC filings."""
    from TerraFin.data.cache.manager import CachePayloadSpec
    from TerraFin.data.cache.registry import get_cache_manager

    rcept_no = rcept_no.strip()
    ensure_dart_configured()
    source = _parsed_source(rcept_no)
    manager = get_cache_manager()
    manager.register_payload(
        CachePayloadSpec(
            source=source,
            namespace=DART_PARSED_NAMESPACE,
            key=source,
            ttl_seconds=ttl_for("dart.parsed"),
            frozen_payload=True,
            fetch_fn=lambda: parse_dart_document(download_dart_document(rcept_no)),
        )
    )
    return manager.get_payload(source).payload  # type: ignore[return-value]


def get_dart_document(rcept_no: str) -> dict[str, Any]:
    """`{rceptNo, markdown, toc, charCount, documentUrl}`; each TOC entry has level, text, slug, lineIndex, charCount."""
    markdown = get_dart_markdown(rcept_no)
    toc = [
        {
            "level": entry["level"],
            "text": entry["text"],
            "slug": entry["slug"],
            "lineIndex": entry["line_index"],
            "charCount": entry["char_count"],
        }
        for entry in build_toc(markdown, max_level=None)
    ]
    rcept_no = rcept_no.strip()
    return {
        "rceptNo": rcept_no,
        "markdown": markdown,
        "toc": toc,
        "charCount": len(markdown),
        "documentUrl": VIEWER_URL.format(rcept_no=rcept_no),
    }


__all__ = [
    "STATEMENT_DIVS",
    "DartConfigurationError",
    "DartError",
    "DartUnavailableError",
    "clear_dart_filings_cache",
    "dart_is_configured",
    "dart_status_message",
    "download_dart_document",
    "ensure_dart_configured",
    "get_dart_document",
    "get_dart_filings",
    "get_dart_markdown",
    "get_dart_statements",
    "parse_dart_document",
    "parse_dart_xml",
    "resolve_corp",
    "resolve_filing_corp",
    "resolve_report_code",
]
