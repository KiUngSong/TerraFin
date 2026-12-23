# TerraFin AGENTS.md

Package paths on this page drop the leading `src/TerraFin/`: `data/` means `src/TerraFin/data/`.

Read this file first when working inside the TerraFin repository.

**Agent / worker dropping in?** Start at [docs/skills/glossary.md](./docs/skills/glossary.md)
for the glossary + start-here map, then
[skills/terrafin/references/tool-lookup.md](./skills/terrafin/references/tool-lookup.md)
for the **"Pick a tool"** table and the **"Don't roll your own"** anti-patterns.
Hand-rolling `urllib`/`requests`/regex against SEC EDGAR (or against any of
TerraFin's already-shipped capabilities) is almost always the wrong move —
the helpers carry rate-limit, cache, and parser semantics the manual path
doesn't.

TerraFin is an **agent-friendly** financial-research toolkit with two
supported usage modes (see [README.md](./README.md) "Two ways to use
TerraFin"):

- **Mode A — Hosted TerraFin Agent.** Runtime in `agent/` +
  `interface/agent/`, browser panel on every page, hidden
  guru routing (Buffett, Marks, Druckenmiller).
- **Mode B — TerraFin as a skill for external agents.** [`skills/terrafin/SKILL.md`](./skills/terrafin/SKILL.md)
  is the source of truth for the public capability surface; external Claude
  Code / Codex / OpenAI Assistants instances consume it directly.

## First stop

- Read [README.md](./README.md) for project shape, install, and the main documentation map.
- Read [skills/terrafin/SKILL.md](./skills/terrafin/SKILL.md) for the
  agent-callable capabilities. Its `## Capability inventory` section is
  generated from the registry — run `python scripts/generate-agent-artefacts.py`
  after adding a capability, and `--check` fails the build when it is stale.
  `terrafin-agent capabilities` prints the live set with a count; no file
  states that number in prose, because nothing would keep it true.

### External HTTP entry point

Talking to a running TerraFin from outside the venv? Hit the HTTP server
directly. Local dev defaults to `http://127.0.0.1:8001`. Discovery surfaces:

- Swagger UI: [`/docs`](http://127.0.0.1:8001/docs) — interactive, executable
- Schema: [`/openapi.json`](http://127.0.0.1:8001/openapi.json) — machine-readable
- Health: `GET /ready`
- Per-route docs: [docs/skills/api-reference.md](./docs/skills/api-reference.md)

Prefer Swagger over hand-written curl snippets — the schema there always
matches the running server.

## Capability surface (current)

HTTP (`/agent/api/*`) is the widest surface — nearly every capability has a
route there. The Python client (`TerraFinAgentClient`) and CLI
(`terrafin-agent`) expose a smaller subset under the same names, so check
before assuming a method exists: `curl $TF/openapi.json` is the authority.

The grouping below is a rough map of the territory, not an inventory. It is
hand-written, it already omits capabilities that exist today, and it will lag
the registry further. `terrafin-agent capabilities` is the inventory; use it
before concluding that something is absent.

- **Data + chart**: `resolve`, `market_data`, `indicators`,
  `indicator_search`, `market_snapshot`, `company_info`, `etf_profile`,
  `earnings`, `financials`, `portfolio`, `economic`, `macro_focus`, `lppl_analysis`,
  `calendar_events`
- **Valuation + fundamentals**: `valuation` (DCF — supports
  `projection_years`, `fcf_base_source`, and turnaround mode via
  `breakeven_year` / `breakeven_cash_flow_per_share` /
  `post_breakeven_growth_pct`), `fcf_history` (3yr-avg / latest-annual / TTM
  candidates + auto-selected source), `sp500_dcf`, `fundamental_screen`,
  `risk_profile`, `beta_estimate`
- **SEC filings**: `sec_filings`, `sec_filing_document`, `sec_filing_section`
- **Sentiment / breadth / market state**: `fear_greed`, `market_regime`,
  `market_breadth`, `sector_strength`, `trailing_forward_pe`, `top_companies`,
  `watchlist`
- **Pattern / similarity**: `patterns`, `similarity_search`
- **FCF detail**: `fcf_history`

Hosted-runtime-only tools (no stateless HTTP route):

- `current_view_context()` — the agent reads which panel and form state the
  user is currently viewing (DCF input form values, FCF history candidates,
  auto-selected DCF base source, Reverse DCF state, SEC filing section in
  view, etc.). **Read-only.** No corresponding `apply_dcf_inputs` /
  `set_form_state` tool exists today; the agent suggests values in
  conversation and the user applies them manually. This gap is tracked.
- `open_chart(...)` — creates a chart artifact bound to the session.
- `read_tool_result(call_id | task_id, offset, limit)`: reads the exact text of an
  earlier tool result in the same session, one slice at a time, when the
  prompt shows it cut; task_id reads a delivered background task's full report.
  **Read-only.**
- `ask_user(question, options)`: shows the user a question with 2 to 4 option
  buttons and ends the turn; the answer arrives as the next user message. See
  [docs/harness/loop.md](./docs/harness/loop.md#5-asking-the-user).

## Persona allowlists

Persona tool access is defined in YAML files under
[`agent/guru/personas/`](./src/TerraFin/agent/guru/personas/). The
`allowed_capabilities` field on each persona is the **single source of
truth**. `_select_guru_worker_tools` (in `agent/guru/worker.py`) still exists
but intentionally does not impose a second hidden allowlist — broad-market
and ticker-specific guru sessions get the same persona-filtered toolset.

To grant or revoke a capability for Buffett / Marks / Druckenmiller, edit
the corresponding YAML.

(`agent/personas/` remains as a compatibility shim that
re-exports `TerraFin.agent.guru.personas`.)

## Choose the right path

### If you want to use TerraFin as a skill

Start with:

- [skills/terrafin/SKILL.md](./skills/terrafin/SKILL.md) — install recipe at
  the top. Install with `./setup` (add `--host claude|codex|opencode` to narrow
  it); it symlinks the host's skill directory at this checkout, so a `git pull`
  here upgrades every host at once. Do not `cp` the directory — a copy stops
  tracking the code it documents and drifts from the API it describes.
- [docs/skills/usage.md](./docs/skills/usage.md)

Use these when the goal is to consume TerraFin through:

- `TerraFin.agent.TerraFinAgentClient`
- `terrafin-agent`
- `/agent/api/*`

### If you are maintaining TerraFin's agent runtime

Start with:

- [docs/harness/hosted-runtime.md](./docs/harness/hosted-runtime.md)
- [docs/harness/architecture.md](./docs/harness/architecture.md)

Use this when changing:

- `agent/`
- `interface/agent/`
- public agent contracts, client methods, CLI commands, or skill docs

When you add a new capability:

1. Register it in `agent/runtime/capability.py`
   (`build_default_capability_registry`). Populate `summary`,
   `cli_subcommand_name` (if exposed via the CLI), `http_route_path`, and
   `response_model_name` so downstream artefacts can derive accurate metadata.
2. Add the tool input schema in `agent/contracts/tool_contracts.py`
   (`HOSTED_TOOL_CONTRACTS`).
3. Add the HTTP route to
   `interface/agent/data_routes.py` (the `http_route_path` you
   declared above). Skip it only for a capability that genuinely cannot work
   outside a live session; then say why in the registration comment **and** add
   the name to `CAPABILITIES_WITHOUT_ROUTE` in
   `tests/agent/test_capability_parity.py`, which otherwise fails the build with
   `capabilities missing http_route_path`.
4. Add the recipe / worked example to
   [skills/terrafin/SKILL.md](./skills/terrafin/SKILL.md) — recipe sections
   stay hand-edited. Also add a row to the "Pick a tool" table in
   [skills/terrafin/references/tool-lookup.md](./skills/terrafin/references/tool-lookup.md).
5. Update the relevant persona YAML in
   `agent/guru/personas/` if it should be persona-callable.
6. Run `python scripts/generate-agent-artefacts.py` to refresh the
   sentinel-bounded "Capability inventory" list in SKILL.md and the "Route
   summary" table in `docs/skills/usage.md`. The `package-smoke` CI job runs
   `--check` mode and fails if artefacts are stale. Verify locally with
   `terrafin-agent capabilities --name <new-cap>`.

### If you are adding or extending a feature

Start with:

- [docs/reference/feature-integration.md](./docs/reference/feature-integration.md)

Use this when deciding:

- where the core logic should live
- which UI, chart, agent, docs, and test surfaces must also be updated

## Important rule

Do not create a parallel agent-only shortcut path that bypasses TerraFin's
shared optimized processing pipeline.

Repository hygiene rule:

- `tests/` is only for automated pytest files such as `test_*.py`
- manual notebooks belong under `notebooks/`
- manual notebooks should not use a misleading `test_` filename prefix

For public features:

- data acquisition and normalization belong in the data layer
- reusable math belongs in analytics
- page and session composition belong in the interface layer
- structured programmatic exposure belongs in the agent layer

## Inside TerraFin's code

- SEC filings: in data-layer code (route handlers, batch jobs), use
  `fetch_and_parse_filing` from `TerraFin.data.providers.corporate.filings.sec_edgar`.
  It is the only path that appends 8-K exhibits. Calling `download_filing` and
  `parse_sec_filing` yourself skips them.
- Model catalog: use `list_provider_catalog()` and
  `get_provider_catalog(provider_id)` from `TerraFin.agent.models.management`. Do not
  import the private `_PROVIDER_CATALOG` dict. It can change without notice.

## Related docs

- [docs/reference/data-layer.md](./docs/reference/data-layer.md)
- [docs/guides/interface.md](./docs/guides/interface.md)
- [docs/reference/chart-architecture.md](./docs/reference/chart-architecture.md)
- [docs/reference/analytics.md](./docs/reference/analytics.md)
- [docs/reference/analytics-notes.md](./docs/reference/analytics-notes.md) — DCF model details
  including the `auto` cascade, turnaround schedule math, and projection
  horizon.
- [docs/skills/api-reference.md](./docs/skills/api-reference.md) — per-route documentation
  for `/stock/api/*` and `/agent/api/*`.
- [docs/reference/caching.md](./docs/reference/caching.md)
