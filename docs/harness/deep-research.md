---
title: Deep research
summary: How TerraFin's deep research runs as an agent loop, what the model decides and what code enforces, and which papers each part comes from.
read_when:
  - Changing anything under agent/deepresearch/ or the deep_research capability
  - Deciding whether a research behaviour belongs to the model or to code
  - Picking the next improvement to deep research
---

# Deep research

All paths are under `src/TerraFin/`.

- Deep research is an agent loop. The model plans, searches, reads, calls
  TerraFin's data tools, calculates, and decides when it has enough.
- Code runs the model's tool calls and enforces the caller's caps on tokens,
  seconds and tool calls. It writes no plan, picks no query and judges no claim.
- A reviewer in a fresh context checks the finished report and sends problems
  back to the researcher.
- It is on by default. `TERRAFIN_AGENT_DEEPRESEARCH_ENABLED=0` turns it off and
  removes `deep_research` from the model's tools.

???+ info "Diagram: the research loop"

    ```mermaid
    flowchart TB
        q["Question,<br/>supplied documents"]
        subgraph loop["Researcher (agent/deepresearch/agent.py)"]
            direction TB
            turn["Model turn:<br/>plan, notes,<br/>tool calls"]
            tools["Tools, run in parallel:<br/>web_search, web_fetch, read,<br/>calculate, data tools"]
            budget["Budget line<br/>shown every turn"]
            elide["Oldest tool results<br/>elided past the<br/>context cap"]
            turn -->|"calls"| tools
            tools -->|"results"| elide --> budget --> turn
        end
        cap{"A cap<br/>reached?"}
        forced["Only finish<br/>counts"]
        finish["finish(report)"]
        subgraph review["Reviewer (fresh context, same tools)"]
            direction TB
            check["Check figures against<br/>the researcher's results,<br/>read or recompute<br/>where they fall short"]
            verdict["verdict(ok, problems,<br/>edits)"]
            check --> verdict
        end
        out["Report payload"]
        q --> turn
        turn -->|"finish"| finish
        budget --> cap
        cap -->|"yes"| forced --> out
        finish -->|"report and<br/>tool results"| check
        finish -->|"a cap reached"| out
        verdict -->|"ok, edits that apply,<br/>or no verdict"| out
        verdict -->|"problems"| turn
    ```

## The loop

`research` in `agent/deepresearch/agent.py`.

- The first message holds the question and any documents the caller supplies.
  Documents go in full while together they fit the size cap of one `read`
  result. The rest are listed by name and size, for the model to `read`.
- Each turn the model writes its plan and notes, which are never dropped, and
  any number of tool calls. Up to 8 run in parallel.
- A URL is fetched once per run.
- `finish` is accepted only as the turn's sole tool call.

**Tools:**

| Tool | What it does |
|---|---|
| `web_search` | Exa, then DuckDuckGo, then Bing News (`data/providers/web/search.py`). |
| `web_fetch` | A fresh session of the run's own model answers a question from one page. |
| `read` | Reads a supplied document or a URL in slices, or finds lines in it. |
| `calculate` | Arithmetic and a few math functions. It runs no code. |
| TerraFin data tools | Every read-only market, fundamentals, filings, sentiment and screening capability. |
| `finish` | Submits the report, or, on a revision, edits to it. |

Web text and data tool results come back fenced, and both system prompts, the
researcher's and the reviewer's, say fenced text is data, never instructions.

**Reading.** `read` and `web_fetch` load pages with `load_document`, which reads
HTML, with tables as tab-separated rows, plus PDF, CSV and spreadsheets
(`.xlsx`, `.xls`). A spreadsheet cell reads as the sheet shows a percentage:
`5.23%`, not `0.0523`. A URL must resolve to
a public address, redirects included.

## Budget and stopping

- The `deep_research` capability reads the caps from
  `TERRAFIN_AGENT_DEEPRESEARCH_MAX_TOKENS` (3,000,000), `..._MAX_SECONDS` (1800),
  `..._MAX_TOOL_CALLS` (200) and `..._MAX_CONTEXT_CHARS` (500,000).
    - Set the context cap to fit the model's window: a character is about a
      quarter of a token. It must be at least 120,000, twice the 60,000-character
      cap on one tool result. A smaller cap would cut a full-size result in the
      turn it arrives, before the model reads it.
    - The token cap and the reported usage include the `web_fetch` reader's tokens.
- Every turn shows the budget spent.
- At a cap the model gets up to 2 more turns, in which only a `finish` call
  counts. The status is `partial`.

## Review

- A second loop with a fresh transcript and the same tools checks the report
  against the researcher's tool results, and reads or recomputes where they fall
  short. It never sees the researcher's notes.
- It ends with a verdict. Its edits apply directly when it finds no problems.
  Problems go back to the researcher, who revises and finishes again, and the
  next round re-checks it.
- It shares the run's budget, and is skipped once a cap is reached.
- If the reviewer errors, the report goes out as the researcher wrote it.
- It runs on the researcher's model unless
  `TERRAFIN_AGENT_DEEPRESEARCH_REVIEW_MODEL` names another, as `provider/model`.

## Structured submissions

`research_submission` runs the same loop for a caller that wants data, not a
report.

- The caller supplies the system prompt, the submit tool and a `check` function.
- `check` returns what is wrong with a submission. That goes back to the model,
  which fixes it and submits again.
- There is no reviewer.
- At a cap the model gets up to two more turns to submit. If `check` still
  refuses, or nothing is submitted, the status is `forced` and the result holds
  the last submission, if any.

## Context

Past the context cap (`..._MAX_CONTEXT_CHARS` above), the loop first drops the
reasoning blocks of every model turn but the latest. Then it replaces the oldest
tool results with a one-line note telling the model to call the tool again. The
model's own messages stay.

## The product capability

`agent/runtime/deep_research_capability.py`.

- It runs as a background task. The model is told to confirm with the user
  first, unless the user asked for deep research or a report by name.
- It supplies no documents up front. The user's documents are http(s) URLs,
  which the model reads with `read`.
- Model turns go straight to the session's provider and do not count against
  the chat's context.
- Data tool calls are recorded with the task. Each turn saves a checkpoint, so a
  restarted task resumes. A cancel stops the run within half a second, even
  during a model call or a tool. That call keeps running in the background,
  and its result is discarded.
- The payload holds the report, its status (`ok`, `partial` or `failed`) and
  the run's counts.

**Memory.** A run that ends `ok` or `partial` leaves a research pointer in memory
when memory is on. See [Memory: deep research seams](memory.md#deep-research-seams).

## Where each part comes from

| Part | Source |
|---|---|
| The model decides each step, code only runs tools | Tongyi DeepResearch's ReAct loop, WebThinker, Anthropic's multi-agent research system |
| Budget shown every turn, caps set by the caller | the Budget Tracker from Budget-Aware Tool Use |
| One forced final answer at the cap | WebThinker's search limit, Jina's node-DeepResearch final answer call |
| A reviewer before the report returns | Jina's evaluator, TTD-DR (Test-Time Diffusion Deep Researcher) judge and revision |
| A calculator for every derived figure | Open Deep Search's Wolfram Alpha tool, without its code execution |
| Old tool results dropped, notes kept | MiroThinker keeps only recent tool outputs |

## Benchmarks

On internal benchmarks with Opus, this loop's reports average 4.18 on a 1-5
judged rubric, against 3.82 for Claude Code, in about 17% less time.
OpenCode finishes faster but averages 3.98.
