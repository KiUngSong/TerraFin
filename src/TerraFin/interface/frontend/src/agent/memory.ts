// Reads what the agent's memory reports on messages and in the memory routes. Pure: no React, no fetch.

export interface MemoryHolding {
  symbol: string;
  detail: string;
}

export interface MemoryInterest {
  symbol: string;
  why: string;
  asOf: string;
}

export interface MemoryResearchNote {
  taskId: string;
  title: string;
  asOf: string;
}

const text = (value: unknown) => (typeof value === 'string' ? value.trim() : '');

const records = (value: unknown): Record<string, unknown>[] =>
  Array.isArray(value) ? value.filter((item): item is Record<string, unknown> => !!item && typeof item === 'object') : [];

const CAPTURE_WORD: Record<string, string> = {
  recorded: 'Saved',
  added: 'Added a fill to',
  closed: 'Closed',
};

// The server's focus ticker, as `focus_ticker` in agent/runtime/session.py computes it from the same calls.
export const focusTicker = (calls: { inputs?: Record<string, unknown> }[]): string | null => {
  for (let index = calls.length - 1; index >= 0; index -= 1) {
    for (const key of ['ticker', 'symbol']) {
      const value = calls[index].inputs?.[key];
      if (typeof value === 'string' && value.trim()) {
        return value.trim();
      }
    }
  }
  return null;
};

// The row under a user message for what its turn wrote to memory, or '' for nothing.
export const capturedMemoryRow = (metadata?: Record<string, unknown>) =>
  records(metadata?.capturedMemory)
    .filter((item) => text(item.symbol) && CAPTURE_WORD[text(item.action)])
    .map((item) => `${CAPTURE_WORD[text(item.action)]} ${text(item.symbol)} ${text(item.kind) || 'holding'}`)
    .join(' · ');

export const readHoldings = (payload: unknown): MemoryHolding[] =>
  records((payload as Record<string, unknown> | null)?.holdings).map((holding) => {
    const cost = holding.cost_basis;
    const fills = records(holding.add_ons).length;
    return {
      symbol: text(holding.symbol),
      detail: [
        cost !== null && cost !== undefined && String(cost).trim() ? `cost ${String(cost).trim()}` : 'cost not recorded',
        text(holding.size_hint),
        fills > 0 ? `${fills} added fill${fills === 1 ? '' : 's'}` : '',
        text(holding.as_of) ? `as of ${text(holding.as_of)}` : '',
      ]
        .filter(Boolean)
        .join(' · '),
    };
  });

export const readInterests = (payload: unknown) => {
  const body = (payload as Record<string, unknown> | null) || {};
  return {
    notes: records(body.interest_notes).map(
      (note): MemoryInterest => ({ symbol: text(note.symbol), why: text(note.why), asOf: text(note.as_of) })
    ),
    watchlistCount: records(body.watchlist).length,
  };
};

// total counts every kept note; the route returns only the newest of them.
export const readResearchNotes = (payload: unknown): { notes: MemoryResearchNote[]; total: number } => {
  const body = (payload as Record<string, unknown> | null) || {};
  const notes = records(body.research_notes)
    .map((note) => ({ taskId: text(note.task_id), title: text(note.title), asOf: text(note.as_of) }))
    .filter((note) => note.taskId);
  const total = typeof body.total === 'number' ? body.total : notes.length;
  return { notes, total };
};
