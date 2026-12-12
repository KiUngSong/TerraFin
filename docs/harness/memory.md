---
title: Memory
summary: How TerraFin's agent memory captures, stores, recalls and shows facts across chats, where it meets deep research, and what it does not do.
read_when:
  - Changing anything under agent/memory/ or the memory tools and routes
  - Changing what the model sees on every request
---

# Memory

Paths are under `src/TerraFin/` unless they start with `tests/`, `scripts/` or
`docs/`.

- Memory keeps four kinds of fact across chats: the market situation, the
  user's holdings, why the user watches a symbol, and pointers to past
  deep-research runs.
- **The model reads memory only when a question needs it**, by calling a
  memory tool. Stored facts never enter the prompt otherwise.
- One flag turns it on: [Configuration](#configuration). Why it is built this
  way: [Memory design](memory-design.md).

| Term | Meaning |
|---|---|
| Chat capture | One model call per user message that saves any holding the user states. |
| Memory hint | One fixed paragraph (`MEMORY_HINT` in `agent/memory/hook.py`) pinned to every model request while memory is on. It says memory exists and which tool reads what. |
| Overview | What `working_memory` returns: market claims, a holdings summary, the watchlist count and an optional focus ticker's memory, within a character budget. |
| Focus ticker | The symbol the overview's FOCUS section is about. The model picks it when it calls `working_memory`. The drawer and the deep research pointer instead use the latest `ticker` or `symbol` argument among the session's tool calls (`focus_ticker` in `agent/runtime/session.py`), so the two can differ. |

```mermaid
flowchart TD
    msg["User message"] --> bt
    subgraph turn["One turn of the agent loop (TerraFinHostedAgentLoop)"]
        direction TB
        bt{"Is memory on?<br/>(before_turn hook)"}
        cap["Record holdings the user says they hold, bought or sold<br/>(chat capture: extract_holdings())"]
        step["Build the model request, adding the memory hint when on<br/>(_turn_options(), pinned_context hook)"]
        model["Model<br/>(through its provider)"]
        adapter["Run the tool the model called<br/>(tool adapter: memory tools offered only when on)"]
        tools["Every other tool<br/>(same as without memory)"]
        reply["Reply"]
        bt -->|"on"| cap --> step
        bt -->|"off: no capture, no hint,<br/>no memory tools"| step
        step --> model
        model -->|"tool call"| adapter
        adapter -->|"any other tool"| tools
        adapter -->|"tool result"| step
        model -->|"final reply"| reply
    end
    store[("Memory store<br/>(AgentMemoryService, SQLite agent_memory)")]
    cap <-->|"reads what is held,<br/>writes what the user says they hold, bought or sold"| store
    adapter <-->|"memory tool reads or writes,<br/>only when the model calls one"| store
    task["A deep research run finishes<br/>(background task, after_completion hook)"] -->|"research pointer"| store
    news["NexTick Daily site, read in the background<br/>(refresh_in_background())"] -->|"market claims"| store
```

- Memory is one turn hook, `MemoryTurnHook`, on `TerraFinHostedAgentLoop`.
- The model decides whether a turn needs memory. When it calls no memory tool,
  the turn runs the same loop and tools as without memory. Only the pinned
  hint, chat capture and the listed memory tools differ.

## Stage by stage

### 1. Capture

| Writer | Writes | Code |
|---|---|---|
| Chat capture | Holdings | `capture_holdings_from_utterance` in `agent/memory/service.py` |
| Model tools | Holdings and reasons to watch; retires market claims | [Surfaces](#surfaces) |
| Newsletter | Market claims | `agent/memory/newsletter_feed.py`, through `upsert_market_claims` in `agent/memory/writers.py` |
| `POST /agent/api/put-market-state` | One manual market claim, HTTP only | `agent/service/service.py` |
| Deep research | Research pointers | [Deep research seams](#deep-research-seams) |

Expiry ([Store](#2-store)) and the drawer's reset only remove.

**A holding has two writers in the same turn.**

- Chat capture runs first, before the model sees the message, and saves what
  the user stated.
- The model's `remember_holding` and `close_holding` are the fallback for what
  capture missed. The `[CAPTURED THIS TURN]` lines tell the model what capture
  saved, and both tool descriptions tell it to save, or close on a full sale,
  only a holding not listed there, or to correct one.
- A fact saved by both is one active row: an identical write is a no-op, and
  a differing one supersedes the active row ([Store](#2-store)).
- The fallback follows its own rules, not capture's:
    - On a held name, a plain `remember_holding` replaces the cost basis, so
      its description keeps that for a correction and asks for `add_on=true`
      on a further buy.
    - `add_on=true` refuses a name not held, while capture's add creates the
      holding with no cost.
    - Only capture refuses a short stated over a long position.

**Chat capture** (`extract_holdings` in `agent/memory/extractor.py`):

- The turn waits for one model call on the session's own model, with no tools
  and an 8 s timeout. A failed or late call writes nothing, and the turn goes
  on. A message over 4,000 characters is skipped.
- It records only the user's own done trades and current holdings, as
  `remember`, `add`, `correct` or `close`.
    - It records nothing for a question, plan, hypothetical, someone else's
      trade, a doubt about whether the user holds the name at all, a partial
      sell or an options trade.
- The service writes in one transaction.
    - A fact against the held direction, such as a short on a name held long,
      writes nothing.
    - A buy at a new price over a known cost is an add-on fill. The cost basis
      does not move.
- What it saved is pinned for that turn as `[CAPTURED THIS TURN]`, so the model
  does not save the same buy again.

**Model tools.** The model can set, add to and close holdings, and set or
forget a watched symbol's why. It can retire a market claim the user says is
wrong, but never write one. Market claims come from the
[NexTick Daily](https://nextickdaily.com) newsletter and the manual HTTP
route.

**Newsletter.** While memory is on, a turn starts a background read of the
site at most every 6 hours per process, so no turn waits on it. The read takes
the newest issue in `manifest.json` and parses the "Today's Focus" blocks of
its English page, `/en/<date>/`, with no model call. Each block becomes one
`tactical` claim:

- The claim is the block's title. The text under it is not stored, and a
  title with a number is skipped as the day's print.
- The key is the title. The manifest's `focus_blocks` are the issue's plan,
  not the blocks that shipped, so their keys are not used.
- A title is that day's headline, so none is a `theme`.

In one transaction the writer upserts each claim and supersedes this source's
claims missing from the batch. A batch with no valid claim retires nothing. An
issue no newer than every newsletter claim already stored is skipped, so a
reread never undoes a manual fix or a retirement. A failed read keeps the
stored claims.

**Two market writers share keys.** The newsletter and the manual route write
the same `(horizon, key)` space:

- Any write replaces the active row for its `(horizon, key)`. A newer
  newsletter issue overwrites a manual fix.
- A manual fix keeps the replaced row's rank, so it keeps its overview slot.
- When the newsletter drops a key, it retires its own row and any manual fix
  of it, however many times the fix was fixed.
- `regime` lives only in `structural`, and `_cap_overflow` only in `tactical`
  (`SIDECAR_HORIZONS`), so no writer can leave two active.

### 2. Store

`agent/memory/store.py` keeps all four compartments in one SQLite table,
`agent_memory`.

- **Row states** are `active`, `superseded`, `closed` or `forgotten`. Tools and
  routes skip `forgotten`, but the row stays on disk.
- **Writes** supersede the active row with the same identity, and
  `supersedes_id` keeps the history. A write equal to the active row is a
  no-op. Each write is one `BEGIN IMMEDIATE` transaction.
- **Expiry.** Holdings, interest notes and structural claims never expire.
    - A theme claim retires after 90 days, and a tactical, regime or overflow
      claim after 14 (`_EXPIRE_AGE_DAYS` in `agent/memory/projector.py`). That
      is twice the age at which it shows as stale.
    - A research pointer retires after 90 days (`_RESEARCH_EXPIRE_DAYS`).
    - Retirement runs on the next read through the overview, `market_state`,
      `research_notes` or `memory_get`.
- **File:** `TERRAFIN_AGENT_MEMORY_DB_PATH`, else `agent_memory.sqlite3` next to
  the session database, else in the state directory
  ([Configuration](#configuration)).
- **Mongo mirror** (`agent/memory/mongo_mirror.py`): with a Mongo URI set, each
  write upserts every changed row by `id`. A failure is logged and retried on
  the next write. Nothing reads the mirror back.

## Compartments

Every record class is in `agent/memory/contracts.py`.

| Compartment | Class | Identity | Holds |
|---|---|---|---|
| `market` | `MarketStateItem` | `(horizon, key)` | A claim of one or two sentences, its `horizon` (`structural`, `theme`, `tactical`), `source`, `evidence` and `rank`. Key `regime` is the climate line. Live-data keys such as `fear_greed` are never stored. |
| `holding` | `Holding` | symbol | `cost_basis`, `size_hint` (`short` marks a short) and up to 10 `add_ons`. An add-on never moves the cost basis. |
| `interest_note` | `InterestNote` | symbol | `why`: the user's reason to watch it. The watchlist, not memory, owns which symbols are watched. A note needs the symbol on the watchlist only when written: it stays after the symbol leaves, and FOCUS and `memory_get` still show it. |
| `research_note` | `ResearchNote` | `question_hash` | `task_id`, `title`, `tickers`, `report_status`. No question text, claim or figure. |

## What the model sees

| When | What | Built by |
|---|---|---|
| Every request, while the flag is on | The memory hint | `MEMORY_HINT` in `agent/memory/hook.py` |
| A turn where chat capture saved something | `[CAPTURED THIS TURN]` and how to fix it | `project_captured` in `agent/memory/projector.py` |
| When the model calls `working_memory` | The overview | `project_working_memory` in `agent/memory/projector.py` |
| When the model calls another read tool | Full rows | [Surfaces](#surfaces) |

The overview, in order:

- **Header:** check live prices with tools, holdings, interests and research
  titles never change a factual answer, and MarketState is as of the last close.
- **MARKET:** the regime line, then at most 1 structural, 3 theme and 3
  tactical claims, then the overflow line.
    - A fresh claim takes a slot before a stale one. A stale line ends in
      `[stale]`: past 7 days for tactical, 45 for theme. Structural never goes
      stale.
- **HOLDINGS:** at most 6 open positions, then at most 6 closed ones.
- **INTERESTS:** the watchlist count only.
- **FOCUS:** with a focus ticker, its holding, reason to watch and at most 2 research
  pointers.

Budget:

- The overview is at most 2400 characters (`DEFAULT_WORKING_MEMORY_CHAR_BUDGET`),
  or 2408 after a hard trim.
- To fit, it drops research pointers, oldest first, then FOCUS, then cuts the
  text and ends it with `…[WorkingMemory truncated]`.

The pinned text goes into the provider's system text, never the transcript, so
compaction never cuts it. The hint never changes, so it keeps the prompt cache.
A capture turn changes the pinned text for that turn only.

## Deep research seams

Deep research's side: [Deep research](deep-research.md).

- **No memory goes into a research run.** `research()` accepts a background
  `context`, but the `deep_research` capability leaves it empty.
- **A finished run leaves a pointer** (`MemoryTurnHook.after_completion`) when
  it ends `ok` or `partial` with a report and both flags are on.
    - It holds the focus ticker, the title with every number removed, and a
      hash of the question and the focus ticker.
    - One pointer per question and focus ticker stays active. A pointer older than 90 days
      retires.
    - A run that finished before the last reset leaves none.
- **Where it shows:** the overview shows the focus ticker's pointers while deep
  research is on. `research_notes`, `memory_get` and the drawer always do. The
  report itself is readable only in the session that ran it.

## Surfaces

**Tools.** Registered in `agent/runtime/capability.py` under category
`portfolio_memory`. `MEMORY_TOOL_NAMES` in `agent/memory/flag.py` names them.

| Tool | Does | Model gets it |
|---|---|---|
| `market_state` | Active MarketState claims, with an optional horizon filter | Yes |
| `holdings_snapshot` | Active holdings, and the last close of each symbol not held now | Yes |
| `interests_snapshot` | Interest notes and the live watchlist | Yes |
| `research_notes` | The newest active pointers, `limit` 1 to 100, default 20 | Yes |
| `memory_get` | One symbol's holding, interest note and pointers | Yes |
| `remember_holding` | Sets a holding, or with `add_on` records a fill | Yes |
| `close_holding` | Closes a holding, or with `forget` forgets it | Yes |
| `remember_interest` | Sets the why for a watched symbol | Yes |
| `forget_interest` | Forgets the why | Yes |
| `retire_market_claim` | Retires a MarketState claim | Yes |
| `working_memory` | The overview, for an optional focus ticker | Yes |
| `put_market_state` | Writes a manual MarketState claim | Never |

- A refused write returns `memory_write_refused` to the model, and the turn
  goes on. Refusals include:
    - `remember_holding` with `add_on` refuses a name not held.
    - `remember_interest` refuses a symbol not on the watchlist, or any symbol
      while the watchlist cannot be read.
- No tool has a CLI command or a `TerraFinAgentClient` method, and none is in
  the generated skill docs.

**Routes.** One per tool under `/agent/api` (`interface/agent/data_routes.py`),
plus `reset-memory`.

- POST routes take only a JSON body, so a cross-site page cannot call them.
- `reset-memory` (`{"confirm": true}`) forgets every holding, interest note and
  research pointer. MarketState stays. It answers 409 while a turn or
  background task runs.
- With the flag off, every route answers 503 `agent_memory_disabled`.

**UI** (`interface/frontend/src/agent/`): a Memory button opens a drawer
(`MemoryDrawer.tsx`) with Holdings, Interests, Research notes, Overview and a
Reset. The button hides while memory is off. A message where capture saved
something shows a row such as "Saved NVDA holding".

## Configuration

| Variable | Effect | In `.env.example` |
|---|---|---|
| `TERRAFIN_AGENT_MEMORY_ENABLED` | Off by default. `1`, `true`, `yes` or `on` turns memory on (`agent/memory/flag.py`) | Yes |
| `TERRAFIN_AGENT_DEEPRESEARCH_ENABLED` | On by default. The deep research pointer also needs it on | Yes |
| `TERRAFIN_MEMORY_NEWSLETTER_URL` | The newsletter site. Unset: `https://nextickdaily.com`. `off`, `0` or empty: no read | No |
| `TERRAFIN_AGENT_MEMORY_DB_PATH` | The SQLite file | No |
| `TERRAFIN_AGENT_SESSION_DB_PATH` | Without the variable above, memory sits next to this file | No |
| `TERRAFIN_STATE_DIR` | Without either variable above, memory sits in this directory | No |
| `TERRAFIN_MONGODB_URI`, then `MONGODB_URI` | Turns the mirror on | Yes |
| `TERRAFIN_MEMORY_MONGODB_DATABASE` | Mirror database. Unset: `TERRAFIN_WATCHLIST_MONGODB_DATABASE`, else `terrafin_status_db` | No |
| `TERRAFIN_MEMORY_MONGODB_COLLECTION` | Mirror collection. Unset: `agent_memory` | No |

With the flag off, nothing is captured, pinned or written, the tools are left
out and the routes answer 503. `MemoryStore` still works when called directly,
as in tests.

## Known limits

- One store per running TerraFin, with no user identity. TerraFin assumes each
  person runs their own instance, not one shared server, so every chat in an
  instance shares the same holdings and interests.
