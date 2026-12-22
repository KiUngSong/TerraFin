---
title: API Reference
summary: Route map for TerraFin's page APIs, chart APIs, and hosted assistant APIs.
---

# API Reference

- TerraFin serves one FastAPI application with several route families.
- The deeper behavior and state model live in [Interface Overview](../guides/interface.md).
- OpenAPI is available at `/openapi.json`.

## Root And Operational Routes

| Method | Path | Purpose |
|--------|------|---------|
| `GET` | `/` | Redirect to the terminal page |
| `GET` | `/health` | Multi-component status page (HTML, 30 s in-process cache, `?refresh=1` to force) |
| `GET` | `/health.json` | Same data as JSON |
| `GET` | `/ready` | Readiness endpoint |
| `GET` | `/resolve-ticker?q=...` | Resolve a query string to a ticker symbol and company name (no `/stock/api/` prefix) |

## Chart

Prefix: `/chart/api/*`

Key routes:

- `GET /chart/api/chart-data`
- `POST /chart/api/chart-data`
- `POST /chart/api/chart-view`
- `GET /chart/api/chart-selection`
- `POST /chart/api/chart-selection`
- Series routes:
    - `POST /chart/api/chart-series/add`
    - `POST /chart/api/chart-series/set`
    - `POST /chart/api/chart-series/progressive/set`
    - `POST /chart/api/chart-series/progressive/backfill`
    - `POST /chart/api/chart-series/remove`
    - `GET /chart/api/chart-series/names`
    - `GET /chart/api/chart-series/search`

## Terminal

Prefix: `/terminal/api/*`

Representative routes include breadth, valuation, and cache-backed widget
payloads.

- Current widget contract and private-access fallback behavior: see
  [Interface Overview](../guides/interface.md).
- Watchlist routes: listed in the [Watchlist](#watchlist) section below.
- SPX GEX snapshot: `GET /stock/api/gex?ticker=SPX`
- SPX GEX history: `GET /terminal/api/spx-gex-history`

## Watchlist

Prefix: `/terminal/api/watchlist*`

| Method | Path | Body | Description |
|--------|------|------|-------------|
| `GET` | `/terminal/api/watchlist` | — | Full snapshot |
| `POST` | `/terminal/api/watchlist` | `{symbol, tags?}` | Add symbol |
| `DELETE` | `/terminal/api/watchlist/{symbol}` | — | Remove symbol (optional `?group=` to scope) |
| `PATCH` | `/terminal/api/watchlist/{symbol}/tags` | `{tags, mode}` | Set/add/remove tags (`mode`: `set`\|`add`\|`remove`, default `set`) |
| `GET` | `/terminal/api/watchlist/groups` | — | List groups with counts |
| `POST` | `/terminal/api/watchlist/groups` | `{name}` | Create group |
| `DELETE` | `/terminal/api/watchlist/groups/{tag}` | — | Delete group |
| `POST` | `/terminal/api/watchlist/groups/rename` | `{old, new}` | Rename group |
| `PUT` | `/terminal/api/watchlist/groups/order` | `{groups: [name, ...]}` | Persist group order |
| `PUT` | `/terminal/api/watchlist/groups/{group}/item-order` | `{symbols: [ticker, ...]}` | Persist item order within group |
| `PUT` | `/terminal/api/watchlist` | `{symbols: [{symbol, tags}]}` | Bulk update all symbols and tags |

## Market Insights

Prefix: `/market-insights/api/*`

Representative routes include:

- guru portfolio views
- top-company payloads
- S&P 500 DCF payloads
- market-regime and macro widgets
- sector strength and S&P 500 52-week highs

## Stock Analysis

Prefix: `/stock/api/*`

Representative routes include:

- `GET /stock/api/overview?ticker=...`
- `GET /stock/api/dcf?ticker=...&projectionYears=5|10|15`
- `POST /stock/api/dcf?ticker=...` accepts a `StockDCFRequest` body to override
  derived inputs. Beyond the existing `baseCashFlowPerShare`, `baseGrowthPct`,
  `terminalGrowthPct`, `beta`, `equityRiskPremiumPct`, `currentPrice` fields, the
  body supports:
    - `projectionYears` (5 | 10 | 15): explicit DCF horizon.
    - `fcfBaseSource` (`auto` | `3yr_avg` | `ttm` | `latest_annual`): picks the
      base FCF/share.
        - `auto` cascades 3yr_avg → annual → ttm. Default is `auto`.
    - `breakevenYear`, `breakevenCashFlowPerShare`, `postBreakevenGrowthPct`:
      when all three are supplied, the model switches to **turnaround mode**.
        - The base FCF/share input becomes the *current* (possibly negative) FCF.
        - The schedule linearly interpolates from current FCF to the breakeven
          value across `breakevenYear` years.
        - It then compounds at the post-breakeven rate, fading toward terminal growth.
- `GET /stock/api/reverse-dcf?ticker=...`
- `POST /stock/api/reverse-dcf?ticker=...` takes optional body overrides: `baseCashFlowPerShare`,
  `terminalGrowthPct`, `beta`, `equityRiskPremiumPct`, `currentPrice`, `projectionYears` (1–20, default 5),
  `growthProfile` (`high_growth` | `early_maturity` | `fully_mature`, default `early_maturity`)
- `GET /stock/api/beta-estimate?ticker=...`
- `GET /stock/api/gex?ticker=`: GEX snapshot (regime, spot, zero-gamma, call/put walls, by-strike and by-expiration buckets)
- `GET /stock/api/fcf-history?ticker=...&years=10` returns annual FCF/share
  history plus the base candidates the DCF would use:
    - `history`: chronological list of `{year, fcf, fcfPerShare}` (NaN years
      dropped, oldest→newest).
    - `ttmFcfPerShare`, `ttmSource`: most recent trailing-12-month value from
      quarterly cashflow when ≥4 quarters available, else latest annual.
    - `candidates`: `{threeYearAvg, latestAnnual, ttm}` per-share values, each
      nullable when the underlying data is absent.
    - `autoSelectedSource`: which candidate the backend's `auto` cascade would
      pick under the current data (one of `3yr_avg`, `annual`, `quarterly_ttm`,
      `missing`).
        - These response values differ from the `fcfBaseSource` input values:
          `ttm` input → `quarterly_ttm` response, `latest_annual` input →
          `annual` response.
        - **Do not pass `autoSelectedSource` back as `fcfBaseSource` directly.**
    - `sharesOutstanding`, `sharesNote`: caveat that per-year FCF/share is
      computed using *current* sharesOutstanding (no per-year dilution
      adjustment).

## Calendar

Prefix: `/calendar/api/*`

Representative routes include macro and earnings event payloads plus
session-scoped calendar selection state.

## Agent Data APIs

Prefix: `/agent/api/*`

The [route summary](usage.md#route-summary) lists every route, generated
from the capability registry. `/openapi.json` on a running server is the
authority.

The Korean DART routes (`/agent/api/dart-filings`, `dart-filing-document`,
`dart-filing-section`, `dart-financial-statements`) need `OPENDART_API`.
Without it they return 503 with error code `dart_not_configured`, as does
`/agent/api/filed-statements` for a 6-digit KRX code.

## Hosted Agent Runtime

Prefix: `/agent/api/runtime/*`

Core routes:

- `GET /agent/api/runtime/agents`
- Session routes:
    - `POST /agent/api/runtime/sessions`
    - `GET /agent/api/runtime/sessions`: list all sessions
    - `GET /agent/api/runtime/sessions/{session_id}`
    - `DELETE /agent/api/runtime/sessions/{session_id}`: archive session
    - `POST /agent/api/runtime/sessions/{session_id}/messages`
    - `POST /agent/api/runtime/sessions/{session_id}/interrupt`: stop the running turn. No further tool runs, and the next model call writes the answer.
    - `GET /agent/api/runtime/sessions/{session_id}/tasks`
    - `GET /agent/api/runtime/sessions/{session_id}/approvals`
- Task routes:
    - `GET /agent/api/runtime/tasks/{task_id}`
    - `POST /agent/api/runtime/tasks/{task_id}/cancel`
- Approval routes:
    - `GET /agent/api/runtime/approvals/{approval_id}`
    - `POST /agent/api/runtime/approvals/{approval_id}/approve`
    - `POST /agent/api/runtime/approvals/{approval_id}/deny`

## Session Model

The important rule for route consumers is that stateful APIs are session-scoped.

- chart and calendar state default to the `"default"` session unless overridden
- browser flows usually use a per-tab session id
- hosted assistant sessions are persisted separately from chart sessions

For the implementation details, read [Interface Overview](../guides/interface.md) and
[Hosted Runtime](../harness/hosted-runtime.md).
