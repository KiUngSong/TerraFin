---
title: Data Acquisition Layer
summary: How TerraFin resolves names, normalizes outputs, and fetches public and private data.
read_when:
  - Adding a new data provider or indicator
  - Debugging data fetch failures or cache issues
  - Understanding how DataFactory resolves a ticker or indicator name
  - Working with TimeSeriesDataFrame or PortfolioDataFrame
---

# Data Acquisition Layer

Package paths on this page drop the leading `src/TerraFin/`: `data/` means `src/TerraFin/data/`.

The data layer lives under `data/`. Its job is to hide provider
differences behind a small set of entry points and return predictable output
shapes.

For deployment and upstream data-usage responsibilities, see
[License & Data Rights](../development/legal.md).

For most callers, the important pieces are:

- `DataFactory` for fetching data
- `TimeSeriesDataFrame` for chart-ready time series
- `HistoryChunk` for progressive chart-history loading
- `PortfolioOutput` for 13F holdings data

## Architecture

```
Routes / Agent / Frontend
        ↓
   DataFactory ──── CacheManager (uniform cache for all sources)
        ↓
   Providers (all return predefined contracts only)
   ├── yfinance        (market data, fundamentals)
   ├── FRED            (economic indicators)
   ├── market indicator (VIX, MOVE, ...)
   ├── economic        (UNRATE, M2, derived indicators)
   ├── private_access  (CAPE, fear/greed, breadth, P/E spread — HTTP to a private data server)
   ├── SEC EDGAR       (filings, 13F)
   └── corporate       (yfinance fundamentals)
```

## Rules of the road

These hard rules apply to every provider, every route and every agent
capability.

- **Contracts are the only return type.** All providers return ONLY a
  predefined contract from `data/contracts/`. No ad-hoc dicts
  (`{date, cape}` etc.), ever.
- **`DataFactory` is the single facade.** Routes, the agent, and the frontend
  never call providers directly. They go through `DataFactory`.
- **Caching is unified.** All caching goes through `CacheManager`. Providers
  themselves are pure fetchers.
- **`private_access` must shape to TerraFin contracts.** A private data server
  that serves this endpoint MUST shape its responses to match the contracts in
  this repo. Contract definitions in
  `data/contracts/` are the source of truth.
- **Adding a new data type is a four-step pattern, no exceptions:**
    1. Define a contract in `data/contracts/` (or reuse an existing one).
    2. Write a provider that returns that contract.
    3. Register the provider with `DataFactory`.
    4. Cache through `CacheManager`, not a provider-local cache.

## Contracts

Source: `data/contracts/` (canonical list in
[`__init__.py`](https://github.com/KiUngSong/TerraFin/blob/main/src/TerraFin/data/contracts/__init__.py))

Every provider's public return type is one of the contracts below.

### `TimeSeriesDataFrame`

- Location: `data/contracts/dataframes.py`
- Subclass of `pd.DataFrame`
- Columns kept (in order): `time`, `open`, `high`, `low`, `close`, `volume`
- Validation:
    - `close` is required after normalization.
    - `time` must parse as datetime.
    - Rows are sorted by `time` and de-duplicated.
    - Non-positive prices are dropped.
    - Column aliases (`Date`, `datetime`, `Close`, ...) are normalized.
    - On failure the constructor returns an empty frame with the canonical
      schema.
- Carries `.name` (series label) and `.chart_meta` (chart-side metadata).
- Example: `df = factory.get("AAPL")` → `TimeSeriesDataFrame` chart-ready.

### `HistoryChunk`

- Location: `data/contracts/history.py`
- Dataclass with `frame: TimeSeriesDataFrame`, `loaded_start`, `loaded_end`,
  `requested_period`, `is_complete`, `has_older`, `source_version`.
- Used for progressive chart loading. Bounds and flags let the frontend
  decide whether to backfill older history.
- Example: `chunk = factory.get_recent_history("S&P 500", period="3y")` →
  seed window plus `has_older=True` to drive the backfill request.

### `PortfolioDataFrame` and `PortfolioOutput`

- Location: `data/contracts/dataframes.py`
- `PortfolioDataFrame` is a `pd.DataFrame` subclass with a `make_figure()`
  method that renders a Plotly treemap of 13F holdings.
- `PortfolioOutput` (defined alongside `DataFactory`) bundles `info: dict`
  metadata and `df: PortfolioDataFrame`.
- Validation: `Stock` / `Ticker` / `% of Portfolio` / `Updated` /
  `Recent Activity` columns are expected by `make_figure()`.
- Example: `out = factory.get_portfolio_data("Warren Buffett")` →
  `out.df.make_figure()` for the treemap.

### `FinancialStatementFrame`

- Location: `data/contracts/statements.py`
- `pd.DataFrame` subclass.
    - Columns are reporting-period dates (ISO strings or `pd.Timestamp`).
    - Rows are line items.
- Required at construction: `statement_type` ∈ {`income`, `balance`,
  `cashflow`}, `period` ∈ {`annual`, `quarterly`}, `ticker`. Column-shape
  validation rejects non-date columns.
- Example: `frame = factory.get_corporate_data("AAPL",
  statement_type="income", period="annual")` → income statement keyed by
  fiscal year.

### `CalendarEvent` and `EventList`

- Location: `data/contracts/events.py`
- `CalendarEvent` is a frozen dataclass with `id`, `title`, `start`
  (timezone-aware datetime, enforced), `category` ∈ {`macro`, `earning`,
  `fed`, `dividend`, `ipo`}, `importance` ∈ {`low`, `medium`, `high`},
  `display_time`, plus optional `description`, `source`, `metadata`.
- `EventList` wraps `list[CalendarEvent]` and supports iteration and
  indexing.
- Example: macro calendar provider returns an `EventList` of FOMC and
  release-date events. The calendar route serializes them directly.

### `TOCEntry` and `FilingDocument`

- Location: `data/contracts/filings.py`
- `TOCEntry`: frozen dataclass with `id`, `title`, `level`, `anchor`.
- `FilingDocument`: dataclass with `ticker`, `filing_type` ∈ {`10-K`,
  `10-Q`, `8-K`, `13F`, `S-1`, `DEF 14A`}, `accession`, `filing_date`,
  `markdown`, `toc: list[TOCEntry]`, optional `metadata`.
- Example: SEC EDGAR provider returns a `FilingDocument` whose `markdown`
  body and `toc` drive the Stock Analysis filings panel.

### `IndicatorSnapshot`

- Location: `data/contracts/indicators.py`
- Frozen dataclass: `name`, `value` (number or string), `as_of`,
  optional `unit`, `change`, `change_pct`, `rating`, `metadata`.
- Use for single-value scalar indicators (current Fear & Greed score, latest
  CAPE, latest Dispersion Index) where a full time series isn't needed.
- Example: `snapshot = factory.get_indicator_snapshot("fear_greed")` returns
  the current Fear & Greed score in `snapshot.value` and `snapshot.rating`.

### `chart_output`

- Location: `data/contracts/markers.py`
- Decorator that normalizes the return of any time-series-shaped
  `DataFactory` method into a `TimeSeriesDataFrame` via `_to_timeseries`,
  tagging the source for cache and debug visibility.
- Not a return type itself, but a marker applied to factory methods that
  promise time-series output.

## DataFactory

Source: `data/factory.py`

```python
DataFactory(api_keys: dict[str, str] | None = None)
```

`DataFactory` is the main entry point. Use `get(name)` when you want TerraFin
to decide where a name belongs, or call a domain-specific method when you
already know the source.

### Resolution order for `get(name)`

1. Market indicator registry (VIX, treasuries, ...)
2. Economic indicator registry (FRED series, macro, ...)
3. Index map + yfinance (tickers, index names)

### Finding the name in the first place

- Every method below takes a name from the catalog.
- The catalog spans four registries: Index, Market, Economic, and chart-only
  custom specs.
- When the exact name is unknown, search rather than guess:

```python
df = DataFactory()
df.search_indicators("trea")
# [IndicatorCatalogEntry(symbol='Treasury-13W', name='Treasury-13W', group='Market'),
#  … 2Y, 5Y, 10Y, 30Y, then TGA, Term Spread, High Yield Spread, … ]
df.list_indicators()          # the whole catalog
```

`resolve` is not `search_indicators`:

- `resolve` matches exact names only.
    - `resolve` answers an unknown string with a fabricated stock row
      (`"trea"` → `type: stock, name: TREA`).
    - **A caller that guesses gets a plausible wrong answer rather than a miss.**
- `search_indicators` covers the three data-layer registries.
    - It does not return the chart's custom indicators, which are registered
      in the interface layer.
    - The `GET /api/ticker-search` route (`ticker_search`) does include them.

Over HTTP the same lookup is `GET /agent/api/indicator-search?q=trea`.

### Which method to call

| Method | Return type | Description |
|--------|-------------|-------------|
| `search_indicators(query, limit=10)` | `list[IndicatorCatalogEntry]` | Find what a series is called, by substring over symbol and description |
| `list_indicators()` | `list[IndicatorCatalogEntry]` | The whole catalog (Index + Market + Economic) |
| `get(name)` | `TimeSeriesDataFrame` | Universal lookup across market indicators, economic indicators, index aliases, and raw tickers |
| `get_recent_history(name, period="3y")` | `HistoryChunk` | Recent seed window used by progressive chart loading |
| `get_full_history_backfill(name, loaded_start=None)` | `HistoryChunk` | Older history to prepend onto an already-seeded chart |
| `get_fred_data(indicator_name)` | `TimeSeriesDataFrame` | Direct FRED lookup by FRED code such as `"UNRATE"` |
| `get_economic_data(indicator_name)` | `TimeSeriesDataFrame` | Human-readable economic lookup such as `"Unemployment Rate"` |
| `get_market_data(ticker_or_name)` | `TimeSeriesDataFrame` | Market lookup through the market provider layer |
| `get_corporate_data(ticker, statement_type="income", period="annual")` | `pd.DataFrame \| None` | Company financials via TerraFin's yfinance-backed statement adapter. |
| `get_portfolio_data(guru_name)` | `PortfolioOutput` | Guru portfolio holdings via SEC EDGAR 13F filings |

The time-series methods are normalized by the `@chart_output` decorator before
they are returned.

Two things that are easy to get wrong here:

- **`period` accepts `30d` / `3m` / `5y` offsets plus `ytd` and `max`.**
    - `max` means no lower bound.
    - Parsing lives in one place, `data/periods.py`.
- **`get_indicator_snapshot(name)` is private-series only**, despite the
  general name.
    - It raises `Unknown indicator snapshot` for a market or economic name.
    - Those names are served by `get_recent_history` / `get_market_data`.

The returned `HistoryChunk.frame` carries lowercase `time` and `close`
columns, with `time` as a column rather than the index.

## Output type conveniences

In practice:

- `TimeSeriesDataFrame.make_empty()` returns an empty frame with the canonical
  schema.
- `.name` and `.chart_meta` survive slicing and pandas operations.
- `FinancialStatementFrame.make_empty(statement_type, period, ticker)`
  creates an empty statement frame with the right metadata for a missing
  source.
- `EventList.make_empty()` and `FilingDocument.make_empty(ticker, filing_type)`
  exist for the same reason: empty results stay typed.

## Provider map

| Domain | Backing source | Typical access path | Notes |
|--------|----------------|---------------------|-------|
| Market prices | yfinance | `get("AAPL")`, `get("S&P 500")`, `get("Shanghai Composite")` | Handles tickers and index aliases |
| Market indicators | Registry-backed market series | `get("VIX")`, `get("MOVE")`, `get("Net Breadth")`, `get("Dispersion Index")` | Mix of yfinance-backed and private-series-backed names resolved before raw tickers |
| Economic series | FRED | `get_fred_data("UNRATE")`, `get("Unemployment Rate")` | Human-readable names map to FRED codes |
| Computed macro indicators | FRED-derived logic | `get("Buffett Indicator")` | Built from public series |
| Credit and risk indicators | FRED and FRED-derived | `get("High Yield Spread")`, `get("Net Liquidity")` | HY spread, RRP, net liquidity, 18M forward rate spread, credit spread |
| Corporate fundamentals | yfinance statement adapter | `get_corporate_data("AAPL")` | Returns a plain pandas frame |
| SEC filings | SEC EDGAR | `get_sec_data(ticker, filing_type)`, `fetch_and_parse_filing(cik, accession, doc, form, include_images)` | Parses 10-K / 10-Q / 8-K, S-1 / F-1 and 424B HTML into markdown + TOC. A registration statement or prospectus is split at the sections its own linked index points to. `find_company(name)` finds a filer's CIK through EDGAR's entity search, including a company with no ticker yet. For 8-K (and 8-K/A), EX-99.x exhibits (earnings press release, CFO commentary) are fetched alongside the cover doc and appended as `## Exhibit 99.x — <label>` sections so the substantive content is reachable. Cached 30 days under the `sec.*` namespaces. |
| Korean filings | OpenDART | `get_dart_filings(corp_code)`, `get_dart_document(rcept_no)`, `get_dart_statements(corp_code, year, report_code, fs_div)` in `data/providers/corporate/filings/dart/` | `resolve_corp` maps a 6-digit KRX stock code to a DART corp code through OpenDART's corp-code file. Report XML becomes markdown with a TOC from the report's own section titles. Statements are XBRL rows (`fnlttSinglAcntAll`) with amounts in won as filed. Needs `OPENDART_API`. Cached under the `dart.*` namespaces. |
| Statements as filed | SEC EDGAR, OpenDART | `get_filed_statements(ticker, period_end)` in `data/providers/corporate/filings/filed.py` | One quarter's consolidated income, balance and cash flow lines with the printed labels, signs and order, and each line's XBRL concept. A US ticker reads its 10-Q (XBRL rendering pages, labels and signs from the printed document); a 6-digit KRX code reads its DART report XML, with concepts joined from `fnlttSinglAcntAll`. Cash flow is this filing's year to date less the previous filing's (`quarter_lines`, shared by both). Money in millions. Cached under `sec.filed_statements` and `dart.filed_statements`. |
| ETF holdings | yfinance, then SEC EDGAR | `get_fund_top_holdings(ticker)`, `get_fund_reported_holdings(ticker)` | See [ETF holdings](#etf-holdings) |
| Guru portfolios | SEC EDGAR 13F | `get_portfolio_data("Warren Buffett")` | Returns `PortfolioOutput` |
| Private dashboard data | Private endpoint with fallbacks | dashboard and market-insights APIs | Watchlist, breadth, trailing-forward P/E spread, CAPE, calendar, fear/greed, top companies, S&P 500 52-week highs |
| Macro events | FRED plus yfinance | calendar API | Fetched locally, but managed through the private-data cache lifecycle |

Registry locations:

- Market indicators: `data/providers/market/market_indicator.py`
- Economic indicators: `data/providers/economic/registry.py`
- Guru portfolio registry: `data/providers/corporate/filings/sec_edgar/guru_cik.json`

If `TERRAFIN_SEC_USER_AGENT` is missing:

- TerraFin still exposes the supported guru list.
- TerraFin treats SEC-backed holdings as disabled.
- The interface and agent API return explicit configuration errors instead of
  silently falling back to third-party proxies.

If `OPENDART_API` is missing, every DART call raises `DartConfigurationError`
naming the variable, and the agent API returns a 503 with code `dart_not_configured`.

### ETF holdings

`build_etf_profile_payload` in `interface/pages/stock/payloads.py` picks one of
two sources:

1. `get_fund_top_holdings`: yfinance's list, at most 10 rows, with no date.
2. `get_fund_reported_holdings`: the fund's latest SEC Form N-PORT, used only when
   the first list looks incomplete. Its date is returned as `holdingsDate`.

yfinance comes first because an N-PORT report is two to five months old and slower
to load. When there is no usable report, the yfinance list is kept. The card calls
that list incomplete if its rows add up to less than 95%.

**When a list counts as incomplete.** Both must be true:

- It has fewer than 10 rows.
- Its weights do not add up to 95% to 105% of the fund.

This is a rule of thumb, because yfinance does not say when it leaves a position
out. A list of 10 rows that lacks a large position, such as a swap, is not detected.

**How an N-PORT report is read:**

- The 10 largest positions are returned.
- Shares, swaps and futures are added together when the filing gives them the same
  identifier.
- Swaps and futures in US dollars count at the full value they track, except
  interest rate and credit swaps. Shorts are negative. Weights can add up to more
  than 100%.
- Positions filed as short-term investment vehicles or repos are left out. Treasury
  bills filed as debt stay in. Bonds are grouped by issuer.
- A report older than 200 days is rejected and not cached, because EDGAR sometimes
  serves an old filing list.
- A report that states its swaps in shares is not used, because their value is
  unknown. It is recognised by a whole-number notional equal to the balance.
- A holding's ticker comes from a search on its ISIN or CUSIP. With no match,
  `symbol` is `null` and the row has no returns.

Funds that file no N-PORT have only the yfinance list. Gold trusts and Korean-listed
ETFs have neither.

### Private access

Private access lets TerraFin's existing pages and APIs show data from an
authenticated endpoint that a deployment runs itself. That data is not part of
the open-source release.

- Private access is optional. If the endpoint is unavailable, TerraFin may fall back to
  local file cache first, then to bundled fixtures or empty defaults,
  depending on the resource.
    - So local or private installs keep working without private credentials, with
      reduced coverage for private dashboard data.
    - **Treat that fallback as an operational convenience for controlled
      deployments, not as a blanket permission to serve cached restricted data
      publicly.**

**The boundary: what lives here, what does not.**

- For any private source, TerraFin owns exactly two things: the **contract**
  (the shape it renders) and the **rendering**.
- TerraFin never fetches or stores private data at its source. This repo has
  no code that collects it, no source-specific database, and no list of the
  services that produce it.
    - How the data is produced and where it is stored is the operator's concern,
      behind the endpoint.
- TerraFin reads whatever conforms and shapes it for display.

Three rules follow:

- **Minimal contracts.** Model only the fields the UI renders.
    - Fields only the producer needs, such as extraction confidence,
      provenance or per-source freshness, stay out of the contract and the
      read path.
- **Missing data renders empty.** When the endpoint returns nothing or is not
  set, the feature renders empty. It never shows an error or a made-up
  placeholder.
- **Collection code stays out.** A private feature may need a Mongo store, a
  scraper, a model client or a per-producer registry.
    - Put that logic in the private data server that runs the endpoint.
    - TerraFin only reads its output over the endpoint.

Configuration via env vars:

| Variable | Description |
|----------|-------------|
| `TERRAFIN_PRIVATE_SOURCE_ENDPOINT` | Base endpoint URL for the private source |
| `TERRAFIN_PRIVATE_SOURCE_ACCESS_KEY` | Header name used for authentication |
| `TERRAFIN_PRIVATE_SOURCE_ACCESS_VALUE` | Header value used for authentication |
| `TERRAFIN_PRIVATE_SOURCE_TIMEOUT_SECONDS` | HTTP timeout (default: 10) |
| `TERRAFIN_SEC_USER_AGENT` | Required SEC EDGAR user-agent string for filings and 13F access |
| `OPENDART_API` | OpenDART API key for Korean DART filings |
| `TERRAFIN_MONGODB_URI` / `MONGODB_URI` | Optional MongoDB backend for watchlist write mode |

Implementation lives under `data/providers/private_access/`.

The private endpoint currently backs these dashboard and market-insight
resources:

- watchlist
- market breadth
- S&P 500 52-week highs by sector
- trailing-forward P/E spread
- CAPE
- calendar data
- fear/greed
- top companies
- market voices (strategist stance/thesis, read-if-present)

### Private series vs private widget

Private-source data in TerraFin should be classified one of two ways. The steps for
adding either are in the
[Feature Integration Guide](feature-integration.md#a2-private-source-series-vs-private-widget).

#### PrivateSeries

Use this when the data should behave like a real TerraFin series.

Requirements:

- normalize to `TimeSeriesDataFrame`
- be usable through `DataFactory`
- return `HistoryChunk` if the chart should load recent history first and
  older history later
- share the same cache and progressive-history contract as other chartable series

Examples:

- `Fear & Greed` when used as a chart/searchable series
- `Net Breadth` as a chart/searchable breadth history series
- `52-Week Highs` (S&P 500 members at a new high, per session) as a chart/searchable series
- `Dispersion Index` (Cboe DSPX archive + yfinance tail) as a chart/searchable series
- `CAPE` and `Trailing-Forward P/E Spread` as chart/searchable series

#### PrivateWidget

Use this when the data is only a dashboard or page payload.

Characteristics:

- arbitrary JSON/dict/list response shape
- simple cache and refresh behavior
- no `DataFactory` or chart progressive-history requirement

Examples:

- top-companies payloads
- S&P 500 52-week highs grouped by sector, with tickers
- dashboard-only summaries that are not intended to become chart series

If TerraFin is deployed publicly:

- Keep those private-source resources behind the authenticated endpoint.
- Public/demo deployments should rely on public providers and bundled
  public-safe fixtures, not warmed private-source caches.

### Watchlist write mode

The watchlist page always remains available in read-only sample mode. Writable
watchlist CRUD is optional and only turns on when MongoDB is configured
through:

- `TERRAFIN_MONGODB_URI` or `MONGODB_URI`
- `TERRAFIN_WATCHLIST_MONGODB_DATABASE`
- `TERRAFIN_WATCHLIST_MONGODB_COLLECTION`
- `TERRAFIN_WATCHLIST_DOCUMENT_ID`

Without those settings, TerraFin keeps the page visible and serves bundled
sample data instead of failing startup.

### Macro events and the private-data lifecycle

Macro calendar events are fetched by TerraFin itself from public sources, not
from the private endpoint. They still participate in the same
`PrivateDataService` refresh and fallback flow as private data so the interface
has one consistent cache lifecycle.

| Module | Path | Responsibility |
|--------|------|----------------|
| Macro calendar | `data/providers/economic/macro_calendar.py` | Fetches release dates from FRED API |
| Macro values | `data/providers/economic/macro_values.py` | Enriches events with Latest/Previous from FRED series observations |
| Cache source | `private.macro` in CacheManager | Daily refresh via `PrivateDataService.refresh_macro()` |

Current limitation: macro events do not yet carry a reliable consensus
`expected` value. The current enrichment step only guarantees actual and prior
values.

## Caching

Provider caches are described in [caching.md](caching.md). The short version:

- public providers such as yfinance and FRED use in-memory plus file cache
    - yfinance also exposes progressive-history helpers backed by `yfinance_v2`
      columnar artifacts for `3Y` seed + full-history backfill flows
- guru portfolios use file cache and participate in manager-driven invalidation
- private-access resources are also registered with the background cache manager
- file cache sits under `~/.terrafin/cache/`

When deploying TerraFin publicly, review private-access cache usage carefully:

- Local cache can preserve previously fetched restricted data.
- **If a deployment mixes public traffic with private-source access, treat
  cache contents as potentially restricted** unless the upstream terms clearly
  allow that storage and display pattern.

## Adding a provider

Use this checklist when extending the data layer:

1. Add a provider function under the correct domain package.
2. Return `TimeSeriesDataFrame` for chartable time series, or a clearly
   different type when the data is not time-series shaped.
3. Register the name in the market or economic registry if it should be
   discoverable through `DataFactory.get(...)`.
4. Add cache behavior only if the source benefits from reuse or background
   refresh.
5. For private-source features, decide explicitly whether the feature is a
   `PrivateSeries` or a `PrivateWidget` before wiring UI, chart, or agent
   surfaces.

## See also

- [feature-integration.md](feature-integration.md) for the cross-layer checklist when a new data capability becomes public
- [interface.md](../guides/interface.md) for the API layer built on top of these outputs
- [chart-architecture.md](chart-architecture.md) for the shared chart session and progressive-history contract
- [analytics.md](analytics.md) for modules that consume `TimeSeriesDataFrame`
- [caching.md](caching.md) for refresh policies and file-cache behavior
