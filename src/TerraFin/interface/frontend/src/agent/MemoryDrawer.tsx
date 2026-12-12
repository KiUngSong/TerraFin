import React, { useEffect, useState } from 'react';
import {
  MemoryHolding,
  MemoryResearchNote,
  readHoldings,
  readInterests,
  readResearchNotes,
} from './memory';

type MemoryDrawerProps = {
  // The session's focus ticker (`focus_ticker` in agent/runtime/session.py). The model passes its own focus.
  focus: string | null;
  load: (url: string) => Promise<unknown>;
  // Forgets the user's holdings, interest notes and research notes.
  reset: () => Promise<unknown>;
  // This tab's own reply is running; the server also refuses a reset while any turn or task runs.
  busy: boolean;
  onOpenResearchNote?: (taskId: string) => void;
};

type Loaded<T> = T | 'failed';

type MemoryView = {
  holdings: Loaded<MemoryHolding[]>;
  interests: Loaded<ReturnType<typeof readInterests>>;
  research: Loaded<{ notes: MemoryResearchNote[]; total: number }>;
  seen: Loaded<string>;
};

const settled = <T,>(result: PromiseSettledResult<unknown>, read: (payload: unknown) => T): Loaded<T> =>
  result.status === 'fulfilled' ? read(result.value) : 'failed';

const NotLoaded: React.FC<{ what: string }> = ({ what }) => (
  <div className="tf-agent-widget__drawer-empty">{what} could not be loaded. Close and reopen to retry.</div>
);

// Memory is written by the agent's tools and by what the user says in chat; the user can only reset it here.
// Each section renders from its own route, so one failed route blanks only its section.
export const MemoryDrawer: React.FC<MemoryDrawerProps> = ({ focus, load, reset, busy, onOpenResearchNote }) => {
  const [view, setView] = useState<MemoryView | null>(null);
  const [showSeen, setShowSeen] = useState(false);
  const [resetStep, setResetStep] = useState<'idle' | 'confirm' | 'working' | 'failed'>('idle');
  const [reloads, setReloads] = useState(0);
  const [resetError, setResetError] = useState('');

  const confirmReset = () => {
    setResetStep('working');
    reset().then(
      () => {
        setResetStep('idle');
        setReloads((count) => count + 1);
      },
      (error: unknown) => {
        // The reset may have committed before the reply was lost, so show what the store holds now.
        setResetError(error instanceof Error ? error.message : '');
        setResetStep('failed');
        setReloads((count) => count + 1);
      }
    );
  };

  useEffect(() => {
    let cancelled = false;
    const focusQuery = focus ? `?focus=${encodeURIComponent(focus)}` : '';
    Promise.allSettled([
      load('/agent/api/holdings-snapshot'),
      load('/agent/api/interests-snapshot'),
      load('/agent/api/research-notes'),
      load(`/agent/api/working-memory${focusQuery}`),
    ]).then(([holdings, interests, research, seen]) => {
      if (!cancelled) {
        setView({
          holdings: settled(holdings, readHoldings),
          interests: settled(interests, readInterests),
          research: settled(research, readResearchNotes),
          seen: settled(seen, (payload) => String((payload as Record<string, unknown> | null)?.text || '')),
        });
      }
    });
    return () => {
      cancelled = true;
    };
  }, [focus, load, reloads]);

  if (!view) {
    return <div className="tf-agent-history__loading">Loading memory...</div>;
  }
  const { holdings, interests, research, seen } = view;
  return (
    <>
      <div className="tf-agent-widget__drawer-section">
        <div className="tf-agent-widget__drawer-header">
          <div className="tf-agent-widget__drawer-title">Holdings</div>
          {holdings !== 'failed' ? (
            <div className="tf-agent-widget__drawer-copy">{holdings.length} recorded</div>
          ) : null}
        </div>
        {holdings === 'failed' ? (
          <NotLoaded what="Holdings" />
        ) : holdings.length > 0 ? (
          holdings.map((holding) => (
            <div key={holding.symbol} className="tf-agent-memory__row">
              <span className="tf-agent-memory__symbol">{holding.symbol}</span>
              <span className="tf-agent-turn__detail">{holding.detail}</span>
            </div>
          ))
        ) : (
          <div className="tf-agent-widget__drawer-empty">None recorded. Tell the agent a position to save one.</div>
        )}
      </div>

      <div className="tf-agent-widget__drawer-section">
        <div className="tf-agent-widget__drawer-header">
          <div className="tf-agent-widget__drawer-title">Interests</div>
          {interests !== 'failed' ? (
            <div className="tf-agent-widget__drawer-copy">{interests.watchlistCount} on watchlist</div>
          ) : null}
        </div>
        {interests === 'failed' ? (
          <NotLoaded what="Interests" />
        ) : interests.notes.length > 0 ? (
          interests.notes.map((note) => (
            <div key={note.symbol} className="tf-agent-memory__row">
              <span className="tf-agent-memory__symbol">{note.symbol}</span>
              <span className="tf-agent-turn__detail">
                {[note.why, note.asOf ? `as of ${note.asOf}` : ''].filter(Boolean).join(' · ')}
              </span>
            </div>
          ))
        ) : (
          <div className="tf-agent-widget__drawer-empty">No interest notes.</div>
        )}
      </div>

      <div className="tf-agent-widget__drawer-section">
        <div className="tf-agent-widget__drawer-header">
          <div className="tf-agent-widget__drawer-title">Research notes</div>
          {research !== 'failed' ? (
            <div className="tf-agent-widget__drawer-copy">
              {research.total > research.notes.length
                ? `newest ${research.notes.length} of ${research.total} kept`
                : `${research.total} kept`}
            </div>
          ) : null}
        </div>
        {research === 'failed' ? (
          <NotLoaded what="Research notes" />
        ) : research.notes.length > 0 ? (
          research.notes.map((note) => (
            <div key={note.taskId} className="tf-agent-memory__row">
              <span className="tf-agent-turn__detail">
                {[note.title, note.asOf ? `as of ${note.asOf}` : ''].filter(Boolean).join(' · ')}
              </span>
              {onOpenResearchNote ? (
                <button
                  type="button"
                  className="tf-agent-turn__raw-toggle"
                  onClick={() => onOpenResearchNote(note.taskId)}
                  aria-label={`Open the research report: ${note.title}`}
                >
                  Open
                </button>
              ) : null}
            </div>
          ))
        ) : (
          <div className="tf-agent-widget__drawer-empty">No research notes. A finished deep research run leaves one.</div>
        )}
      </div>

      <div className="tf-agent-widget__drawer-section">
        <div className="tf-agent-widget__drawer-header">
          <div className="tf-agent-widget__drawer-title">Overview</div>
          {seen !== 'failed' ? (
            <button
              type="button"
              className="tf-agent-turn__raw-toggle"
              onClick={() => setShowSeen((current) => !current)}
              aria-expanded={showSeen}
            >
              {showSeen ? 'Hide' : 'Show'}
            </button>
          ) : null}
        </div>
        {seen === 'failed' ? (
          <NotLoaded what="The agent's view" />
        ) : showSeen ? (
          <pre className="tf-agent-turn__raw">{seen}</pre>
        ) : null}
      </div>

      <div className="tf-agent-widget__drawer-section">
        <div className="tf-agent-widget__drawer-header">
          <div className="tf-agent-widget__drawer-title">Reset</div>
          {resetStep === 'confirm' ? (
            <>
              <button type="button" className="tf-agent-turn__raw-toggle" onClick={confirmReset} disabled={busy}>
                Confirm reset
              </button>
              <button type="button" className="tf-agent-turn__raw-toggle" onClick={() => setResetStep('idle')}>
                Cancel
              </button>
            </>
          ) : (
            <button
              type="button"
              className="tf-agent-turn__raw-toggle"
              onClick={() => setResetStep('confirm')}
              disabled={busy || resetStep === 'working'}
            >
              {resetStep === 'working' ? 'Resetting...' : 'Reset memory'}
            </button>
          )}
        </div>
        <div className="tf-agent-widget__drawer-empty">
          {resetStep === 'failed'
            ? `${resetError || 'The reset did not confirm.'} The lists above show what memory holds now.`
            : busy
              ? 'Reset is available once the agent finishes replying.'
              : 'Forgets every holding, interest note and research note. The newsletter\'s market notes stay.'}
        </div>
      </div>
    </>
  );
};
