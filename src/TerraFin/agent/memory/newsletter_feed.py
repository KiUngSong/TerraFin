"""The NexTick Daily newsletter's market claims, parsed from its public site so every install gets its view."""

import json
import logging
import os
import re
import threading
import time
import unicodedata
import urllib.request
from html.parser import HTMLParser

from .flag import agent_memory_enabled
from .service import get_agent_memory_service
from .writers import upsert_market_claims


_logger = logging.getLogger(__name__)

SITE_URL_ENV = "TERRAFIN_MEMORY_NEWSLETTER_URL"
DEFAULT_SITE_URL = "https://nextickdaily.com"
_KEY_CAP = 60
_REFRESH_SECONDS = 6 * 3600
_TIMEOUT_SECONDS = 5.0
# The site refuses Python's default user agent.
_USER_AGENT = "TerraFin"
_lock = threading.Lock()
_last_attempt: float | None = None


def site_url() -> str | None:
    """The site URL, or None when `TERRAFIN_MEMORY_NEWSLETTER_URL` is off, 0 or empty."""
    raw = os.environ.get(SITE_URL_ENV)
    if raw is None:
        return DEFAULT_SITE_URL
    raw = raw.strip().rstrip("/")
    return None if raw.lower() in {"", "0", "off", "false", "no"} else raw


def refresh_newsletter_claims() -> int | None:
    """Store the newest issue's Today's Focus titles as the newsletter's tactical snapshot and return how many.

    Each is that day's headline, so none is a theme, and a title with a number is skipped. The manifest's `focus_blocks` are the issue's plan, not the
    blocks that shipped, so their keys are not used. None when memory or the site is off, or the issue is not newer
    than any newsletter claim ever stored, so a refetch never undoes a manual fix or a retirement."""
    site = site_url()
    if site is None or not agent_memory_enabled():
        return None
    manifest = json.loads(_get(f"{site}/manifest.json"))
    dates = [str(e["et_date"]) for e in manifest if isinstance(e, dict) and e.get("et_date")] \
        if isinstance(manifest, list) else []
    if not dates:
        raise ValueError(f"{site}/manifest.json lists no issue; check the URL.")
    as_of = max(dates)
    stored = [
        item.as_of for item in get_agent_memory_service().store.list_market_state(status=None)
        if item.source == "newsletter"
    ]
    # ISO dates order as strings.
    if stored and as_of <= max(stored):
        return None
    page = f"{site}/en/{as_of}/"
    parser = _FocusTitles()
    parser.feed(_get(page))
    if not parser.titles:
        raise ValueError(f"{page} has no Today's Focus block.")
    # A title with a number is the day's print, which MarketState never holds.
    claims = [
        {"horizon": "tactical", "key": _slug(title), "claim": title, "as_of": as_of, "evidence": [{"ref": page}],
         "rank": rank}
        for rank, title in enumerate(parser.titles, start=1)
        if not any(ch.isdigit() for ch in title)
    ]
    return len(upsert_market_claims(claims, source="newsletter"))


def refresh_in_background() -> None:
    """Refresh at most once per `_REFRESH_SECONDS` per process, on a daemon thread so no turn waits on the network."""
    global _last_attempt
    with _lock:
        now = time.monotonic()
        if _last_attempt is not None and now - _last_attempt < _REFRESH_SECONDS:
            return
        _last_attempt = now
    threading.Thread(target=_refresh_logged, name="memory-newsletter-feed", daemon=True).start()


def _refresh_logged() -> None:
    try:
        refresh_newsletter_claims()
    except Exception:
        _logger.warning("Newsletter refresh failed; memory keeps its stored market claims.", exc_info=True)


def _get(url: str) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
    with urllib.request.urlopen(request, timeout=_TIMEOUT_SECONDS) as response:
        return response.read().decode("utf-8")


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")[:_KEY_CAP]


def _plain(text: str) -> str:
    """`text` without emoji, whitespace collapsed."""
    kept = "".join(ch for ch in text if unicodedata.category(ch) != "So" and ch != "️")
    return " ".join(kept.split())


class _FocusTitles(HTMLParser):
    """The block titles of an issue page's Today's Focus section: its bold paragraphs that are not bullets."""

    def __init__(self) -> None:
        super().__init__()
        self.titles: list[str] = []
        self._in_focus = False
        self._header: list[str] | None = None
        self._title: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        style = (dict(attrs).get("style") or "").replace(" ", "")
        if tag == "span" and "font-size:16px" in style:
            self._header = []
        elif tag == "p" and self._in_focus and "font-weight:700" in style and "text-indent" not in style:
            self._title = []

    def handle_endtag(self, tag: str) -> None:
        if tag == "span" and self._header is not None:
            self._in_focus = _plain("".join(self._header)).replace("’", "'") == "Today's Focus"
            self._header = None
        elif tag == "p" and self._title is not None:
            self.titles.append(_plain("".join(self._title)))
            self._title = None

    def handle_data(self, data: str) -> None:
        for buffer in (self._header, self._title):
            if buffer is not None:
                buffer.append(data)
