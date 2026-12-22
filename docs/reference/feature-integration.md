---
title: Feature Integration Guide
summary: Where new TerraFin logic should live and which UI, chart, agent, docs, and test surfaces must be updated when a feature becomes public.
read_when:
  - Adding a new indicator, market series, macro series, or research endpoint
  - Deciding whether logic belongs in data, analytics, interface, or agent layers
  - Making sure a public feature is wired through UI, chart, and agent surfaces consistently
---

# Feature Integration Guide

Package paths on this page drop the leading `src/TerraFin/`: `data/` means `src/TerraFin/data/`.

TerraFin works best when new features follow one rule:

- put the core logic in the narrowest reusable layer
- connect public surfaces as thin wrappers around that logic

This guide exists to answer two questions:

1. Where should the real logic live?
2. What else must be updated when the feature becomes public?

## The ownership rule

Use this order of responsibility.

### 0. TerraFin is the canonical home for reusable logic

Reusable logic, such as indicator formulas, analysis functions and shared
math, lives in **TerraFin**:

- Other repos, such as a private data server, import it instead of rewriting
  it.
    - Another repo may keep its own copy only for use inside its own pipeline.
- Any function other code builds on belongs in TerraFin.
- Example: `entered_extreme` (`analytics/analysis/patterns/_base.py`) checks
  whether an oscillator crossed into an extreme zone within the last few bars.
    - The RSI pattern (`patterns/meanrev.py`) calls it instead of writing its
      own crossing check.

### 1. Data layer owns acquisition and normalization

Put the feature here when it is about:

- fetching a new market, macro, or economic series
- mapping a new name such as `RRP` or `Reverse Repo`
- progressive history support
- caching behavior
- normalization into `TimeSeriesDataFrame`

Typical files:

- `data/providers/...`
- `data/factory.py`
- registries under `data/providers/market/` or `data/providers/economic/`

Important private-data rule:

- a private-source feature can be a chart series, loading recent history first
  and older history later, only if it is normalized into `TimeSeriesDataFrame`
- otherwise it stays a widget/card payload

### 2. Analytics layer owns reusable computation

Put the feature here when it is about:

- a new indicator formula
- a reusable analysis function
- math that should be shared by chart and agent consumers

Typical files:

- `analytics/analysis/...`
- `interface/pages/chart/indicators/adapter.py` for product-facing overlay output

### 3. Interface routes own presentation-specific composition

Put the feature here when it is about:

- page-specific response shapes
- chart session mutation
- combining existing data or analytics pieces into a page payload
- resolving user-facing page actions

Typical files:

- `interface/pages/chart/...`
- `interface/pages/market_insights/...`
- `interface/pages/stock/...`
- `interface/pages/terminal/...`
- `interface/pages/calendar/...`

Important rule:

- route handlers should compose shared logic
- route handlers should not become the only place where core business logic exists

### 4. Agent layer owns structured agent consumption

Put the feature here when it is about:

- exposing a public capability to agents
- sharing the optimized processing pipeline with programmatic consumers
- adding agent-ready response models, client methods, CLI commands, or skill guidance

Typical files:

- `agent/service/service.py` (capability methods)
- `agent/contracts/schemas.py` (Pydantic response/request DTOs)
- `agent/service/client.py`
- `agent/cli/tasks.py`
- `agent/cli/main.py`
- `interface/agent/data_routes.py`

Important rule:

- the agent layer should wrap the real feature
- it should not reimplement the feature in a private parallel path

## Verification assets rule

Keep verification artifacts separated by purpose.

Use `tests/` when:

- the coverage is automated
- the file is part of normal `pytest` runs
- the artifact should block regressions in CI

Rules for `tests/`:

- use real `test_*.py` files
- do not place `.ipynb` files under `tests/`

Use `notebooks/` when:

- the artifact is a human-guided demo
- the flow is exploratory or instructional
- the notebook is useful for manual research, walkthroughs, or visual checks

Rules for `notebooks/`:

- group notebooks by domain such as `notebooks/analytics/` or `notebooks/interface/`
- do not use a misleading `test_` filename prefix
- if a notebook scenario becomes required regression coverage, convert it into a real pytest case under `tests/`

## Feature types and expected wiring

### A. New time-series name or macro/market series

Examples:

- `RRP`
- a new treasury series
- a new index alias

Core work:

1. Add provider or registry mapping in the data layer.
2. Make sure `DataFactory.get(...)` can resolve the name.
3. If it should support progressive history, wire `get_recent_history(...)` and full-history behavior correctly.

Then check these public surfaces:

- chart search and named-series routes
- Market Insights quick-picks or Stock Analysis if relevant
- agent service methods such as `market_data`, `market_snapshot`, or `macro_focus`
- agent docs and skill task guidance if the feature is intended for general research use

### A1. Adding a new private series or data type — the contract-first flow

Every new data type follows the same four steps:

1. Define a contract in `data/contracts/` if no existing one fits
   (see [Data Layer › Contracts](data-layer.md#contracts) for the canonical
   list).
2. Write the provider so it returns that contract, never an ad-hoc dict.
3. Route the lookup through `DataFactory` so callers go through the single
   facade.
4. Wire caching through `CacheManager` rather than provider-local caches.

For private-source data, the same flow applies:

- A private data server that `private_access` calls must shape its responses
  to the TerraFin contracts.
- The contracts in this repo are the source of truth.

### A2. Private-source series vs private widget

Use `PrivateSeries` when:

- the feature should be searchable as a chart series
- the feature should participate in `DataFactory`
- the feature should use `get_recent_history(...)` and backfill
- the feature may later be used by chart, Market Insights, Stock Analysis, or
  the agent pipeline as time-series data

Requirements for `PrivateSeries`:

- normalize to `TimeSeriesDataFrame`
- expose a stable name through the data layer
- use the same cache/progressive-history contract as other chartable series
- derive dashboard or summary views from the cached series artifact when practical

To add a `PrivateSeries`:

1. On the private server, serve `/series/{key}` in the
   [wire format](private-data-wire-spec.md#timeseriesdataframe). For a current value,
   also serve `/series/{key}/current`.
2. Add a `PrivateSeriesSpec` to `PRIVATE_SERIES` in
   `data/providers/private_access/series_registry.py`. Set `current_cache_namespace`
   only if step 1 serves a current value, and `session_dated=True` if it has one value
   per US trading day.
3. Add a `_private_indicator(...)` entry to `MARKET_INDICATOR_REGISTRY` in
   `data/providers/market/market_indicator.py`. Chart search, `DataFactory` and the
   agent read it from there. Set `period_mean=True` for a daily count or share, so weekly
   and longer charts average it.
4. Add its display name to `_FORCE_REFRESH_INDIRECT_MARKET_INDICATORS` in
   `agent/service/service.py`.

Use `PrivateWidget` when:

- the feature is only a dashboard/info payload
- the payload is not naturally time-series shaped
- chart/backfill/search support is not required

Rules for `PrivateWidget`:

- keep a simple cached JSON payload
- do not force it into the chart pipeline
- do not add chart-specific logic around it unless the product decision changes

To add a `PrivateWidget`:

1. Add its response model to `data/providers/private_access/models/`. The private
   server must match it.
2. In `data/providers/private_access/panels.py`, add its source to `PANEL_SOURCES` and
   its `CachePayloadSpec`, with a loader and an empty fallback, to `_PANEL_SPECS`.
3. Add its TTL to `data/cache/policy.py`, and its name to `_PANEL_NAME_TO_SOURCE` in
   `data/factory.py`.
4. Serve `get_panel_data(name)` from the page's `data_routes.py`. If an agent route
   returns it too, say "(private API)" in the capability summary and run
   `python scripts/generate-agent-artefacts.py`.

### B. New indicator

Examples:

- a new moving-average family
- `RRP spread`
- a new oscillator

Core work:

1. Add the formula in `analytics/analysis/...` when it is reusable math.
2. Adapt it into chart overlay format if it should appear on TerraFin charts.

Then check these public surfaces:

- chart indicator adapter and any auto-overlay logic
- chart search or discovery if the user can add it directly
- `TerraFin.agent.service` indicator computation
- `/agent/api/indicators` contract and docs
- CLI help text and skill docs if it becomes a standard agent-facing indicator

### C. New stock or fundamentals feature

Examples:

- analyst revisions
- valuation summary
- a new statement view

Core work:

1. Put raw fetching in the data/provider layer if it is reusable.
2. Put formatting/composition helpers in the stock module if they are page-specific.

Then check these public surfaces:

- Stock Analysis routes and frontend components
- agent service and agent routes if this should be queryable by agents
- docs if it becomes a supported public research task

### D. Pure UI-only feature

Examples:

- card layout change
- toolbar adjustment
- animation

Core work:

- frontend component or page only

Usually not required:

- agent pipeline changes
- data layer changes

But still check:

- docs if the public workflow materially changed
- tests if interaction behavior changed

## The public-surface checklist

When a feature becomes public, check each box deliberately.

### Data

- provider or registry added
- `DataFactory` resolution updated
- cache and normalization behavior updated
- progressive-history support decided

### Chart and UI

- chart routes updated if the feature is chartable
- page-specific routes updated where relevant
- frontend search, controls, labels, and cards updated
- empty, loading, and error states still make sense

### Agent pipeline

- `agent/service/service.py` updated if the feature should be available to agents
- `agent/contracts/schemas.py` updated if the public response shape changed
- `agent/service/client.py` updated if there is a new stable method or parameter
- `agent/cli/tasks.py` updated if the feature becomes part of a standard task recipe
- `agent/cli/main.py` updated if the feature deserves first-class shell access
- `agent/contracts/tool_contracts.py` schema updated for any new params (input enums, ranges, required fields)
- `agent/runtime/capability.py` capability registration with a description that names the new behaviour (the LLM reads this)
- `interface/agent/data_routes.py` updated with the `/agent/api/*` route the registration declares.
    - HTTP is the only surface that reaches most capabilities, so an HTTP-only agent cannot see the feature without it.
    - Skip the route only for a capability that genuinely cannot work outside a live session.
    - Then leave `http_route_path=None` with a comment saying why, and add the name to `CAPABILITIES_WITHOUT_ROUTE` in `tests/agent/test_capability_parity.py`, which otherwise fails the build.
- `agent/guru/personas/*.yaml` updated if the capability should be persona-callable (Buffett / Marks / Druckenmiller).
    - YAML allowlists are the **single source of truth**, with no hidden override layer.

### Skill and docs

- `docs/skills/usage.md` updated if agent usage changed (recipe / disclosure prose only: the route summary table is auto-generated, see below)
- `skills/terrafin/SKILL.md` recipe added / updated for the new feature (recipe prose only: the "Capability inventory" list is auto-generated)
- `python scripts/generate-agent-artefacts.py` run to refresh the generated sections between the `generated:...:begin` and `:end` comments in SKILL.md and `usage.md`. CI guard: `pytest tests/agent/test_generated_artefacts_match.py` fails if you forget
- `docs/guides/interface.md`, `docs/reference/data-layer.md`, `docs/reference/chart-architecture.md`, or `docs/reference/analytics.md` updated where appropriate
- `README.md` updated if the feature changes the public product story

### Tests

- data/provider tests
- route contract tests
- agent service/client/CLI tests if agent-visible
- frontend tests where practical, or at least a build/runtime check for UI work

## Decision rule for agent updates

When adding something like `RRP`, ask:

- Is this now part of TerraFin's supported research surface?

If yes:

- the agent pipeline should be updated too

If no:

- it can stay internal to the data or UI layer for now

A public research capability must exist in both the UI and the agent path,
never in only one.

## Example: adding `RRP`

A good implementation order would be:

1. Add `RRP` resolution in the data layer.
2. Confirm `DataFactory.get("RRP")` returns a normalized `TimeSeriesDataFrame`.
3. Decide whether `RRP` belongs in macro or index search and Market Insights.
4. If `RRP` should be chartable, ensure chart routes and search can resolve it.
5. If agents should analyze it, make sure `market_data`, `market_snapshot`, or `macro_focus` can use it through the shared service.
6. Update the skill and docs if `RRP` is something agents should know to use.
7. Add tests at the data and agent/interface levels.

## Example: private-source `Fear & Greed` vs `CAPE`

`Fear & Greed` needs two shapes:

- as a dashboard widget, it needs a latest-score payload
- as a chartable series, it needs `TimeSeriesDataFrame` plus recent/backfill behavior

The scalable pattern is:

- define one private series contract for the chartable time series
- derive widget/card payloads from that series cache when possible

`Net Breadth` follows this pattern too: it remains a dashboard metric, but
its chart/search exposure comes from a private series contract rather than from
the widget payload.

S&P 500 52-week highs use both shapes from one stored record:

- The daily count is a `PrivateSeries`, `52-Week Highs`.
- The sector and ticker breakdown is a `PrivateWidget`, `new_highs`.

## Example: DCF turnaround mode (worked end-to-end)

Use this as a template when adding similar valuation/fundamental capabilities.

- The goal: let users value companies whose current FCF is negative but whose
  thesis is a future turn (MOH, SK Hynix during cycle bottoms, biotech,
  restructuring stories).
- The standard DCF grows one base FCF per share at a growth rate. When that
  base is zero or negative, it returns `insufficient_data`, so these companies
  got no value.

Layer-by-layer landing zone:

| Layer | What changed | File(s) |
|---|---|---|
| Analytics | Added `_build_turnaround_schedule` (linear interp pre-breakeven; compounded post-breakeven fading to terminal). Added `_select_stock_fcf_base` selector (auto / 3yr_avg / ttm / latest_annual cascade). Added `_three_year_avg_fcf`, `_latest_annual_fcf`, `_quarterly_ttm_fcf` helpers. | `analytics/analysis/fundamental/dcf/inputs.py` |
| Analytics | New override fields (`fcf_base_source`, `breakeven_year`, `breakeven_cash_flow_per_share`, `post_breakeven_growth_pct`) on the model. | `analytics/analysis/fundamental/dcf/models.py` |
| Analytics | Presenter switches to the explicit-schedule path when turnaround fields are set; bear/base/bull scenarios apply YoY shifts to the schedule. | `analytics/analysis/fundamental/dcf/presenters.py` |
| Interface | `POST /stock/api/dcf` accepts the new fields via `StockDCFRequest`. | `data/contracts/valuation_models.py`, `interface/pages/stock/data_routes.py` |
| Interface | New `/stock/api/fcf-history` endpoint for the FCF Base Source picker (returns 3yr-avg / latest-annual / TTM candidates + which one `auto` picks). | `interface/pages/stock/data_routes.py`, `interface/pages/stock/payloads.py` |
| Frontend | DCF Workbench: Forecast Horizon segmented control, Turnaround Mode toggle, FCF Base Source segmented control with auto-fill + revert chip, Explain inputs toggle. | `interface/frontend/src/dcf/DcfWorkbench.tsx` |
| Frontend | New `FcfHistoryChart` (right-gutter TTM callout, 3yr Avg dashed line) and `ProjectedFcfChart` (bar / line+band based on horizon, bear/bull whiskers, hover tooltips). | `interface/frontend/src/stock/components/{FcfHistoryChart,ProjectedFcfChart}.tsx` |
| Agent service | `valuation()` accepts `projection_years`, `fcf_base_source`, and the three turnaround fields as keyword args. | `agent/service/service.py` |
| Agent runtime | `valuation` capability description rewritten to teach the LLM when to use turnaround mode. Schema for new params in `agent/contracts/tool_contracts.py`. | `agent/runtime/capability.py`, `agent/contracts/tool_contracts.py` |
| Agent HTTP | `GET /agent/api/valuation` and `/agent/api/fcf-history` HTTP routes (parity with internal tool). | `interface/agent/data_routes.py` |
| Persona | Druckenmiller / Marks / Buffett persona YAML allowlists keep `valuation` accessible. | `agent/guru/personas/*.yaml` |
| Skill | New "DCF turnaround mode" recipe in SKILL.md with a copy-paste MOH example. | `skills/terrafin/SKILL.md` |
| Docs | Turnaround math + base FCF source cascade in Analytics Notes. New POST fields documented in API Reference. New stock page layout + DCF Workbench controls in Interface Overview. | `docs/reference/analytics-notes.md`, `docs/skills/api-reference.md`, `docs/guides/interface.md` |
| View context | Frontend publishes `turnaroundMode`, `breakevenYear`, etc. through the existing `publishAgentViewContext` so `current_view_context()` already exposes them. | `interface/frontend/src/dcf/DcfWorkbench.tsx` (sanitizeStockFormState) |
| Tests | Backend: `_build_turnaround_schedule` unit tests, `_select_stock_fcf_base` cascade tests, API route accepts override tests. Agent service test stub updated to pass kwargs through. Frontend: typecheck + build. | `tests/analytics/test_dcf_inputs.py`, `tests/interface/test_dcf_api.py`, `tests/agent/test_service.py` |

The single most important discipline: **when you add a backend capability,
always land the `/agent/api/*` route in the same PR.**

- If the capability cannot have a route, set `http_route_path=None` with a
  comment saying why.
    - Also add its name to `CAPABILITIES_WITHOUT_ROUTE` in
      `tests/agent/test_capability_parity.py`.

## Practical shortcut

If you are unsure where new logic belongs:

- put raw fetching and normalization in data
- put reusable math in analytics
- put session, view, and page composition in interface
- put structured programmatic exposure in agent

## See also

- [data-layer.md](data-layer.md)
- [analytics.md](analytics.md)
- [interface.md](../guides/interface.md)
- [chart-architecture.md](chart-architecture.md)
- [agent/index.md](../skills/glossary.md)
- [agent/usage.md](../skills/usage.md)
- [agent/architecture.md](../harness/architecture.md)
- [agent/hosted-runtime.md](../harness/hosted-runtime.md)
