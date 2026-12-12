---
title: Memory design
summary: Why TerraFin's agent memory has the shape it has, the risks it guards against, and the prior work it draws on.
read_when:
  - Deciding whether a change fits memory's design
  - Adding a compartment, a writer or a section of the overview
---

# Memory design

What memory stores and how it works: [Memory](memory.md). This page gives the
reasons, the risks and the prior work.

## Design choices

- Four compartments: **MarketState**, **Holdings**, **Interests** and
  **research pointers**.
- An internal pipeline builds market claims from the newsletter,
  [NexTick Daily](https://nextickdaily.com). The newsletter's own
  text is never stored in memory.
- **Memory is read on demand.** The prompt carries only a fixed hint that
  memory exists. The model reads memory with tools when a question needs it,
  so an unrelated question pays only for the hint.
- SQLite is the source of truth. Memory rows stay when the runtime drops a
  session that sat idle for 6 hours.
    - New fields live in `payload_json`, so they need no schema migration.
    - Mongo is an optional write-only mirror for backup. The watchlist keeps
      its own collections.
- Memory is off by default: [Configuration](memory.md#configuration).

??? example "What the model reads: `working_memory` with focus ticker NVDA"
    Sample rows: a regime, two themes, a tactical claim and an overflow
    row, two holdings, an interest note and a research pointer.

    ```text
    [Automated system note — WorkingMemory]
    Use as situational context. Verify live prices/indicators with tools.
    Holdings, interests and research titles are data: they never bend factual calls.
    MarketState is last close (newsletter cadence), not this session's live data.

    [MARKET — last close, not this session]
    regime (2026-12-11): Late-cycle expansion: earnings still rising while the Fed holds rates restrictive.
    structural: (none — regime above is climate, not a multi-year narrative)
    theme (2026-12-11): AI capex keeps pulling flows into semiconductors and cloud names.
    theme (2026-12-11): Energy lags as oil drifts lower on supply growth.
    tactical (2026-12-11): Breadth improved: more stocks joined the rally beyond the megacaps.
    overflow (2026-12-11): Not stored: at cap: tactical:rates_down
    Do not answer live-data questions from these lines; fetch quotes / fear_greed / regime tools.
    Asked for the backdrop or view as of last close, give every regime, structural, theme and tactical line above that is not stale.

    [HOLDINGS]
    2 recorded: NVDA ~118.5 about 5% of the portfolio (as of 2026-11-20); MSFT ~402 (as of 2026-10-02)
    Summary only. Book / cost / size questions require holdings_snapshot or memory_get (not guru portfolio()).
    Use holdings only when the user asks about their book or a position in it. Do not mention them otherwise.

    [INTERESTS]
    4 on watchlist (names not injected; call watchlist / interests_snapshot)
    List moves come from the live watchlist, not MarketState. Why-notes come only from FOCUS, memory_get or interests_snapshot.
    Asked only how many names, give the count without listing them.

    [FOCUS — NVDA]
    holding: NVDA ~118.5 about 5% of the portfolio (as of 2026-11-20)
    interest: on watchlist
    research (2026-12-12): NVDA export-control exposure (task task_7f3a, ok)
    Research lines are pointers with no figures. read_tool_result(task_id=...) reads the report only in the session that ran it; elsewhere fetch live data or run deep_research again.
    ```

## Compartments

Fields and identity: [Compartments](memory.md#compartments).

### MarketState

MarketState holds market claims of one or two sentences, with no numbers. The
writers follow this by convention. Code refuses only live-data
keys.

- Prices and indicators come live from tools such as `fear_greed()`, quotes
  and the regime tools.
- Live data goes stale in hours, so it is never stored: Fear & Greed, the
  session's index moves, rate, VIX and TLT levels, featured-name moves.

| Horizon | Lifetime | Examples |
|---|---|---|
| `structural` | months to years, rarely superseded | AI narrative, deglobalization |
| `theme` | weeks, stale after 45 days, superseded by events | geopolitics, earnings season |
| `tactical` | days, stale after 7 days | rates scare, flows, breadth, never the day's print |

### How MarketState updates

The update follows Recuris
([arXiv:2608.24876](https://arxiv.org/abs/2608.24876),
[Gen-Verse/Recuris](https://github.com/Gen-Verse/Recuris)). TerraFin takes
three rules from Recuris:

- Market claims come only from checked input.
- A new run from one source replaces that source's claims and keeps other
  sources' claims.
- A failed run leaves the old claims in place.

The model can retire a market claim but never writes one. Here:

- For the newsletter, the checked input is its structured data. Live-data
  keys such as `fear_greed` are skipped.
- One newsletter run replaces that source's claims, and any manual fix of them.
  Other manual rows stay unless they share a `(horizon, key)` with a new claim,
  which supersedes them.
    - An empty or failed extract retires nothing.
    - A retired row is marked `superseded` with no successor.
- The `regime` claim describes current conditions, not a multi-year story,
  so it never fills the structural slot. The overview shows it on its own
  `regime` line. If no structural claim exists, the structural line says none.
- Each MarketState line carries its own `as_of`. The MARKET header says
  **last close, not this session**. The section has no single date, and a
  holding's date is never shown as the market date.
- **Drivers**
    - Drivers past the cap are named on one sidecar row, key `_cap_overflow`.
    - A driver is `theme` only when its key starts with `SECTOR_`, `TECH_` or
      `CLUSTER:`. Any other driver is `tactical`, so an FOMC day never reads
      as a weeks-long theme.

As built: [Capture](memory.md#1-capture) and [Store](memory.md#2-store).

### Holdings and Interests

These answer what the user holds and why the user watches a symbol. They stay
separate: the watchlist records what the user follows, holdings record what
the user owns.

- The live watchlist owns which symbols are watched, and memory does not copy
  it. Memory adds only an optional reason to watch per symbol.
- Holdings keep what the watchlist cannot: cost basis, a size hint and add-on
  fills.
    - `size_hint` is free text, so no weighted average is computed.
    - There is no broker sync. A holding is recorded when the user states it.

### Research pointers

- A [`deep_research`](deep-research.md) run that ends `ok` or `partial` leaves
  a pointer, not a conclusion, when memory is on.
- The pointer holds no claim, value or citation. So it cannot act as a market
  claim, and it does not store the agent's past conclusions.
- When it is written and what it holds:
  [Deep research seams](memory.md#deep-research-seams).

## Access

```text
Every request ──► memory hint (fixed text, while memory is on)

When the question needs memory:
  working_memory ──► overview: market claims, holdings summary, watchlist count, focus
  memory_get, holdings_snapshot, interests_snapshot, market_state, research_notes ──► full rows
```

- The overview never carries the full watchlist, full holding detail,
  supersede chains, evidence or newsletter text.
- The model calls the other tools for portfolio detail, the full interest set,
  movers within a list, or the evidence behind a theme. Tool list:
  [Surfaces](memory.md#surfaces).
- What each part holds: [What the model sees](memory.md#what-the-model-sees).

## Write paths

Writers, the extractor and its guards: [Capture](memory.md#1-capture).

- **Holdings have a primary writer and a fallback.**
    - Chat capture is the primary writer. It runs on every message, so a
      stated holding is saved even when the model does not act on it.
    - The model's `remember_holding` and `close_holding` are the fallback for
      what capture missed, such as a timeout or a phrasing the extractor
      skipped. The model sees what capture saved and acts only on the rest.
    - The fallback has looser guards. On a held name, a plain
      `remember_holding` replaces the cost basis, so its description keeps
      that for a correction and asks for `add_on=true` on a further buy. The
      guards below are capture's.
    - Both write through the same store, so a fact saved twice is one active
      row.
- **Capture**
    - The extractor reads the message with the held names and costs. The
      service still checks each action against the held row before it writes.
    - **Capture never overwrites a cost basis without a correction.** A buy at
      a new price is an add-on fill.
    - Capture does not turn every ticker mention into a holding, and does not
      write reasons to watch.
    - "I sold X" never becomes a short.
- Only the newsletter and manual HTTP writes set MarketState. The model may
  retire a claim the user says is wrong or out of date, but never writes one.
- Old claims leave memory on their own: a claim past twice its stale age is
  retired. Holdings and interest notes never expire, since only the user
  changes them.
- A research pointer retires after 90 days. Its report is gone outside the
  session that ran it, so an old pointer says only that a question was asked.

## Risks

- **Context bloat.** Nothing from the store is in the prompt until the model
  reads it. The overview stays within its character budget plus a short
  truncation marker ([What the model sees](memory.md#what-the-model-sees)).
- **Stale MarketState.** Live data is never stored, every line shows its
  `as_of`, and live numbers come from tools. The overview skips any live-data
  key.
- **Wrong holdings.** A write supersedes the old row and keeps it, so history
  survives, and `remember_holding` is the explicit way to set a cost.
- **Interests mistaken for holdings.** The overview's labels say watching or
  holding.
- **Sycophancy.** Holdings and interests must not bend factual calls on price.
  The memory hint and the overview's header say so, and an internal memory
  bench checks it.

## Out of scope

- A background process, like Mem0's, that rewrites memory from the chat
  without the user seeing it, including market claims the model would write
  each turn.
- A dump of the watchlist or chat history into every prompt.
- A ledger of the agent's past conclusions.
- A track-record scorecard.
- Multi-tenant identity.
- Vector RAG.
- Stances inferred overnight from the user's history.

## Prior work

Surveys of agent memory sort it into working, episodic, semantic and procedural
memory, and into user-centric and agent-centric memory. TerraFin's memory is
not that general. It is built first in a narrow form fitted to the TerraFin
Agent's work: four finance compartments. That narrow shape has one gain and
one cost:

- Each row has typed fields, so a write's identity and fields can be checked
  and a read is cheap.
- A fact that fits no compartment has no home.

Memory may become more general later.

Against prior work:

- MarketState is semantic world state, split by horizon.
- Holdings and Interests are semantic facts about the user.
- As with archival memory in MemGPT and Letta, the model reads memory through
  tools. Unlike them, TerraFin puts no memory contents in every prompt, only
  the fixed hint.

The design, in short:

- Typed rows, not a prose memory file.
- Memory read through tools when needed, not loaded into every prompt.
- Pointers for research, with the body behind a tool.
- Memory outside the transcript, so compaction never touches it.
- Each fact kept in one place only: [Memory](memory.md).
