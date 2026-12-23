---
title: Cache System
summary: How TerraFin combines in-memory cache, file cache, and a background manager to keep data fresh.
read_when:
  - Understanding how TerraFin keeps data fresh
  - Tuning cache intervals or policies
  - Registering a new cache source
  - Debugging stale data issues
---

# Cache System

Package paths on this page drop the leading `src/TerraFin/`: `data/` means `src/TerraFin/data/`.

TerraFin uses two cache layers:

- in-memory cache for fast reuse inside the current process
- on-disk cache under `~/.terrafin/cache/` for reuse across restarts

On top of that, TerraFin runs a background `CacheManager` for sources that need
scheduled refresh or scheduled invalidation.

## Architecture overview

```
register sources ─> start() on app startup ─> daemon thread polls every N seconds
                                                 │
                                   ┌─────────────┴─────────────┐
                                   │                           │
                              refresh_fn()               clear_fn()
                           (active fetch)          (invalidate; lazy refill)
                                   │                           │
                              stop() on app shutdown ──────────┘
```

### Key modules

| Module | Path | Responsibility |
|--------|------|----------------|
| `CacheManager` | `data/cache/manager.py` | Runs the poll loop, tracks source state |
| `CachePolicy` | `data/cache/policy.py` | Declares default intervals and env-var overrides |
| Cache registry | `data/cache/registry.py` | Wires callbacks, exposes singleton manager |

The manager persists scheduling state in:

```text
~/.terrafin/cache/.cache_manager_state.json
```

Because of that file, a restart does not reset a `clear_only` source's interval
timer.

## What the manager controls

The background manager only controls registered sources. Today that means:

| Source | Mode | Default interval | Purpose |
|--------|------|------------------|---------|
| `private.market_breadth` | `refresh` | 12 h | Boundary schedule, runs at local midnight/noon |
| `private.trailing_forward_pe` | `refresh` | 12 h | Boundary schedule, runs at local midnight/noon |
| `private.cape` | `refresh` | 1 d | Boundary schedule, runs after local day change |
| `private.calendar` | `refresh` | 1 d | Boundary schedule, runs after local day change |
| `private.macro` | `refresh` | 1 d | Boundary schedule, runs after local day change |
| `private.fear_greed` | `refresh` | 5 min | Interval schedule, keeps the gauge live |
| `private.top_companies` | `refresh` | 1 d | Boundary schedule, runs after local day change |
| `fred.cache` | `clear_only` | 3 d | Invalidate FRED cache and refetch lazily |
| `portfolio.cache` | `clear_only` | 3 d | Invalidate guru portfolio file cache and refetch lazily |
| `ticker_info.cache` | `clear_only` | 12 h | Invalidate ticker info, earnings and fund holdings payloads and refetch lazily |
| `sec_filings.cache` | `clear_only` | 30 d | Invalidate the SEC CIK map, submissions, accession indexes, 8-K exhibits, parsed filings, filed statements and fund holdings |
| `dart_filings.cache` | `clear_only` | 30 d | Invalidate the OpenDART corp-code map, filing lists, statements, parsed reports and filed statements |
| `estimates.cache` | `clear_only` | 3 d | Drop cached estimates |
| `news.cache` | `clear_only` | 1 d | Drop cached headline feeds |
| `fred.observations.<SERIES>` | `refresh` | 6 h | One per FRED series the macro calendar reads, registered on first read |

## Cache modes

### `refresh`

Call `refresh_fn` on a schedule. Use this for data that should stay warm even if
no request is currently hitting it.

Refresh sources can run in two scheduling styles:

- `interval`: due after `interval_seconds` have elapsed
- `boundary`: due once per local schedule slot in `TERRAFIN_CACHE_TIMEZONE`

TerraFin uses boundary scheduling for every private dashboard payload except
`private.fear_greed`:

- daily sources refresh once after the local day changes
- 12-hour sources refresh at the local midnight/noon boundaries

### `clear_only`

Call `clear_fn` on a schedule. The next caller repopulates the cache on demand.
Use this for public providers where background fetching is unnecessary.

At startup, TerraFin only runs sources that are already due. As a result:

- a `clear_only` source's interval still counts from its last run before the
  restart
- a boundary-scheduled source refreshes at startup only if a new local day, or
  for 12-hour sources a local midnight or noon, passed while the server was
  down

## File cache

TerraFin has two on-disk cache styles:

- generic JSON namespace/key files managed by `CacheManager.file_cache_*`
- specialized provider-owned artifacts such as `yfinance_v2`

### Generic JSON file cache

Generic file cache uses a namespace/key layout:

```text
~/.terrafin/cache/<namespace>/<key>.json
```

Each JSON file stores:

```json
{"_cached_at": "<ISO timestamp>", "_payload": ...}
```

Reads check freshness against a TTL supplied by the caller. File I/O is handled
by these static helpers on `CacheManager`:

- `file_cache_read(namespace, key, max_age_seconds)`
- `file_cache_write(namespace, key, payload)`
- `file_cache_clear(namespace, key=None)`

### Specialized yfinance artifacts

yfinance-backed market history uses its own typed artifact layout:

```text
~/.terrafin/cache/yfinance_v2/<safe_key>/
  full/
    meta.json
    time_i64.npy
    close_f64.npy
    open_f64.npy
    high_f64.npy
    low_f64.npy
    volume_f64.npy
```

Important details:

- `full` stores the complete history artifact
- progressive chart loads slice their recent window from `full`. No separate recent artifact exists.
- `meta.json` carries `cached_at`, bounds, schema, and completeness flags

### yfinance read order

For recent-history chart seeds, TerraFin checks:

```text
tail slice from yfinance_v2/full
  -> full memory cache
  -> yfinance_v2/full
  -> upstream full-history download
```

TerraFin slices the recent window from whichever step answers.

- A session-stale tail or `force_refresh` skips straight to the upstream download.
    - If that download raises an error after a session-stale tail, TerraFin serves the stale tail.

For older-history backfill, TerraFin checks:

```text
yfinance_v2/full
  -> full memory cache
  -> upstream full-history download
```

### Recovery chain

When TerraFin tries to satisfy a request, the recovery order is:

```text
in-memory  ->  on-disk cache  ->  upstream fetch  ->  fallback fixture
```

Not every source has a fixture fallback.

### Generic JSON namespaces

| Source | Namespace | Key | Typical TTL |
|--------|-----------|-----|-------------|
| Watchlist | `private_watchlist` | `snapshot` | 24 h |
| Market breadth | `private_breadth` | `metrics` | 24 h |
| P/E spread | `private_pe_spread` | `spread` | 24 h |
| CAPE | `private_cape` | `current` | 7 d |
| Calendar | `private_calendar` | `events` | 7 d |
| Macro events | `private_macro` | `events` | 7 d |
| FRED | `fred` | `{series_name}` | 7 d |
| FRED macro release values | `fred` | `observations.{series_id}` | 6 h |
| Guru holdings | `guru_holdings` | `{guru_name}` | 7 d |
| OpenDART corp codes (listed companies) | `dart.corp_code` | `listed` | 7 d |
| OpenDART filing lists | `dart.list` | `{corp_code}_{bgn_de}_{end_de}_{kind}`; an end of today is `latest`, and with no start too the whole span is `latest`; no kind is `all` | 6 h |
| OpenDART XBRL statements | `dart.statements` | `{corp_code}_{year}_{reprt_code}_{fs_div}` | 1 d |
| DART statements as filed | `dart.filed_statements` | `{corp_code}_{period_end}` | 1 d |
| Ticker for an ISIN or CUSIP (matches only) | `market.listing_symbol` | `{isin_or_cusip}` | 30 d |
| ETF positions from the fund's SEC report | `sec.fund_holdings` | `{ticker}` | 1 d |
| SEC 10-Q statements as filed | `sec.filed_statements` | `{ticker}_{period_end}` | 1 d |

### Specialized namespaces

| Source | Namespace | Layout |
|--------|-----------|--------|
| yfinance | `yfinance_v2` | `<safe_key>/full/` typed artifact |

### Session-aware staleness for `yfinance.full`

- `yfinance.full` carries a 24 h wall-clock TTL like any other source.
    - The TTL alone leaves a gap: an artifact written at 18:00 UTC stays "fresh"
      until 18:00 UTC the next day, even though the US session has closed at
      21:00 UTC and a newer daily bar exists upstream.
- To close the gap, `get_yf_recent_history` does a second freshness check on read.
    - **If the cached artifact's last bar predates the most-recent expected session
      close for the ticker's exchange, the artifact is treated as stale and
      re-fetched automatically.**

Exchange resolution is heuristic and holiday-naive (see
`data/providers/market/session_calendar.py`):

| Ticker shape | Exchange | Close |
|--------------|----------|-------|
| Plain US ticker, `^`-prefixed index | NYSE | 16:00 ET |
| 6-digit numeric (`005930`), `.KS`/`.KQ` suffix | KRX | 15:30 KST |
| Crypto (`BTC-USD`) | n/a (always open) | check skipped |
| Forex (`USDKRW=X`) | n/a (24/5) | check skipped |

- The worst case of holiday-naivete is a single redundant re-fetch on
  exchange holidays that returns the same data.
- The session check never under-refreshes.

If the session-stale auto-refresh itself fails upstream:

- the cached chunk is returned anyway
- **callers that need a hard freshness guarantee should use
  `market_snapshot(force_refresh=True)`**, which propagates upstream
  failures end-to-end

## Configuration precedence

Cache intervals resolve in this order:

1. matching environment variable
2. hardcoded default in `DEFAULT_CACHE_INTERVALS` (`configuration.py`)

Supported configuration keys:

| Source | Config key | Env var |
|--------|------------|---------|
| `private.market_breadth` | `market_breadth` | `TERRAFIN_CACHE_MARKET_BREADTH` |
| `private.trailing_forward_pe` | `trailing_forward_pe` | `TERRAFIN_CACHE_TRAILING_FORWARD_PE` |
| `private.cape` | `cape` | `TERRAFIN_CACHE_CAPE` |
| `private.calendar` | `calendar` | `TERRAFIN_CACHE_CALENDAR` |
| `private.macro` | `macro` | `TERRAFIN_CACHE_MACRO` |
| `private.fear_greed` | `fear_greed` | `TERRAFIN_CACHE_FEAR_GREED` |
| `private.top_companies` | `top_companies` | `TERRAFIN_CACHE_TOP_COMPANIES` |
| `fred.cache` | `fred` | `TERRAFIN_CACHE_FRED` |
| `portfolio.cache` | `portfolio` | `TERRAFIN_CACHE_PORTFOLIO` |
| `ticker_info.cache` | `ticker_info` | `TERRAFIN_CACHE_TICKER_INFO` |
| `sec_filings.cache` | `sec_filings` | `TERRAFIN_CACHE_SEC_FILINGS` |
| `dart_filings.cache` | `dart_filings` | `TERRAFIN_CACHE_DART_FILINGS` |
| `estimates.cache` | `estimates` | `TERRAFIN_CACHE_ESTIMATES` |
| `news.cache` | `news` | `TERRAFIN_CACHE_NEWS` |

For new private refresh sources, the default convention is daily refresh unless
there is a specific reason to keep the payload warmer.

Boundary schedules use `TERRAFIN_CACHE_TIMEZONE` from the runtime config. If
that variable is unset, TerraFin uses `UTC`.

## CacheManager API

```python
from TerraFin.data.cache.manager import CacheManager, CacheSourceSpec
```

### Types

```python
RefreshFn = Callable[[], object]
```

#### CacheSourceSpec (dataclass)

| Field | Type | Description |
|-------|------|-------------|
| `source` | `str` | Unique source identifier |
| `mode` | `str` | In practice, `"refresh"` or `"clear_only"` |
| `interval_seconds` | `int` | Seconds between runs |
| `schedule` | `str` | `"interval"` or `"boundary"` |
| `slots_per_day` | `int` | Number of local boundary slots per day |
| `refresh_fn` | `RefreshFn \| None` | Called in refresh mode (default `None`) |
| `clear_fn` | `RefreshFn \| None` | Called in clear_only mode (default `None`) |
| `enabled` | `bool` | Whether the source is active (default `True`) |

#### CacheSourceState (dataclass)

| Field | Type | Description |
|-------|------|-------------|
| `spec` | `CacheSourceSpec` | The source specification |
| `last_run_at` | `datetime \| None` | Timestamp of last execution |
| `last_success_at` | `datetime \| None` | Timestamp of last successful execution |
| `last_error` | `str \| None` | Error message from last failure |
| `last_anchor_at` | `datetime \| None` | Persisted interval anchor, mainly used by `clear_only` sources |
| `last_result_kind` | `str \| None` | Last outcome kind: `fresh`, `stale`, `fallback`, or `error` |
| `last_schedule_key` | `str \| None` | Last completed local boundary slot for boundary-scheduled sources |

### Methods

| Method | Signature | Description |
|--------|-----------|-------------|
| `__init__` | `(poll_seconds: int = 30, timezone_name: str = "UTC")` | Create a manager that polls every `poll_seconds` using the given cache timezone |
| `register` | `(spec: CacheSourceSpec) -> None` | Register a cache source |
| `register_payload` | `(spec: CachePayloadSpec) -> None` | Register a manager-owned JSON payload source |
| `get_payload` | `(source: str, *, force_refresh: bool = False, allow_stale: bool = True, allow_fallback: bool = True) -> CachePayloadResult` | Read-through access for registered payload sources |
| `refresh_payload` | `(source: str, *, allow_stale: bool = True, allow_fallback: bool = True) -> CachePayloadResult` | Force-refresh a payload source |
| `clear_payload` | `(source: str) -> None` | Clear one payload source from memory and file cache |
| `set_payload` | `(source: str, payload: dict \| list) -> None` | Seed or overwrite a payload source |
| `refresh_due_sources` | `(force: bool = False) -> None` | Refresh sources that are due; pass `force=True` to refresh all |
| `start` | `() -> None` | Start the background daemon thread |
| `stop` | `() -> None` | Stop the background thread |
| `clear_all` | `() -> None` | Clear every registered source |
| `get_status` | `() -> list[dict]` | Return status dicts with `source`, `mode`, `intervalSeconds`, `schedule`, `slotsPerDay`, `enabled`, `lastRunAt`, `lastSuccessAt`, `lastError`, `lastResultKind` |

Internal methods (`_run_source`, `_is_due`, `_loop`) are not part of the public
API. Do not call them directly.

## Cache registry

- The registry module provides the singleton `CacheManager` and registers the
  default scheduled sources.
- Sources that serve a payload register themselves as `CachePayloadSpec`
  entries.
- The manager refreshes them, falls back to stale data, and reads and writes
  their file cache.

```python
from TerraFin.data.cache.registry import (
    get_cache_manager,
    reset_cache_manager,
    clear_all_cache,
    refresh_all_due,
)
```

### Functions

| Function | Description |
|----------|-------------|
| `get_cache_manager()` | Return the singleton `CacheManager`; initializes it with `TERRAFIN_CACHE_TIMEZONE` and registers defaults on first call |
| `reset_cache_manager()` | Reset the singleton manager; mainly for tests |
| `clear_all_cache()` | Clear all registered cache sources |
| `refresh_all_due(force: bool = False)` | Refresh due sources (or all when `force=True`) |

The internal `_register_default_sources(manager)` does two things:

- register scheduled policy entries such as `private.market_breadth`,
  `private.top_companies`, `private.fear_greed`, and the other `private.*`
  payload sources
- attach clear functions only for the `clear_only` provider caches such as
  `fred.cache`, `portfolio.cache`, `ticker_info.cache`, and `sec_filings.cache`

## API endpoints

| Method | Path | Description |
|--------|------|-------------|
| `GET` | `/terminal/api/cache-status` | Return status of all registered sources |
| `POST` | `/terminal/api/cache-refresh?force=true` | Trigger refresh of due sources (or all if `force=true`) |

- **Use the endpoint, not `file_cache_clear`, to invalidate a running server.**
    - The serving process holds its own in-memory source state, so clearing the file
      from another process leaves it serving the stale payload.
    - This is the usual reason an upstream data fix "does nothing". For example,
      `private.calendar` holds for 7 days. A re-scrape by the private data server
      stays invisible until a forced refresh inside the TerraFin server.

## Extending the cache system

To register a new cache source:

```python
from TerraFin.data.cache.manager import CacheSourceSpec
from TerraFin.data.cache.registry import get_cache_manager

spec = CacheSourceSpec(
    source="my_provider.cache",
    mode="clear_only",           # or "refresh"
    interval_seconds=3600,
    clear_fn=my_clear_function,  # for clear_only mode
    # refresh_fn=my_refresh_fn,  # for refresh mode
    enabled=True,
)

manager = get_cache_manager()
manager.register(spec)
```

### Checklist

1. Choose `refresh` only when the source truly needs proactive warming.
2. Prefer `clear_only` for public providers that can fetch on demand.
3. Keep the callback idempotent and safe to run from a background thread.
4. Add an env var only if you want the interval to be operator-configurable.

## See also

- [data-layer.md](data-layer.md) for how providers use these caches
- [interface.md](../guides/interface.md) for the dashboard endpoints that expose cache status
