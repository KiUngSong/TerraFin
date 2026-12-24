import React, { useEffect, useState } from 'react';
import InsightCard from '../../terminal/components/InsightCard';
import { useTerminalStore } from '../../terminal/store';
import { withBase } from '../../shared/basePath';

interface StrengthRow {
  symbol: string;
  name: string;
  scores: Record<string, number | null>;
  rsi14: number | null;
}

interface SectorRow extends StrengthRow {
  subsectors: StrengthRow[];
}

interface SectorStrengthPayload {
  asOf: string | null;
  windows: string[];
  benchmark: StrengthRow;
  sectors: SectorRow[];
  korea: SectorRow;
}

type Theme = 'dark' | 'light';

const RAMP = {
  dark: { even: [24, 29, 36], ahead: [27, 106, 70], behind: [134, 45, 58], text: '#e6e9ee' },
  light: { even: [240, 239, 236], ahead: [142, 209, 168], behind: [241, 166, 170], text: '#111110' },
} as const;

// tone in [-1, 1]: sign picks the hue, magnitude its distance from neutral.
const toneStyle = (tone: number | null, theme: Theme): React.CSSProperties => {
  if (tone == null) return {};
  const { even, ahead, behind, text } = RAMP[theme];
  const end = tone >= 0 ? ahead : behind;
  const t = Math.min(Math.abs(tone), 1);
  return { background: `rgb(${even.map((c, i) => Math.round(c + (end[i] - c) * t)).join(', ')})`, color: text };
};

const signed = (value: number) => {
  const digits = Math.abs(value).toFixed(2);
  if (digits === '0.00') return digits;
  return `${value < 0 ? '−' : '+'}${digits}`;
};

const byScore = (window: string) => (a: StrengthRow, b: StrengthRow) =>
  (b.scores[window] ?? -Infinity) - (a.scores[window] ?? -Infinity) || 0;

// Every row uses the same columns, so they line up across the raised panels.
const rowStyle = (windows: number): React.CSSProperties => ({
  display: 'grid',
  gridTemplateColumns: `minmax(204px, 2.4fr) repeat(${windows}, minmax(46px, 1fr)) 34px`,
  columnGap: 3,
  alignItems: 'center',
  padding: '0 8px',
});
const CELL: React.CSSProperties = {
  display: 'grid',
  placeItems: 'center',
  height: 28,
  borderRadius: 4,
  fontVariantNumeric: 'tabular-nums',
  fontSize: 'var(--tf-fs-xs)',
  whiteSpace: 'nowrap',
};
const HEAD: React.CSSProperties = { ...CELL, color: 'var(--tf-muted)', fontWeight: 600 };
const LABEL: React.CSSProperties = {
  display: 'flex',
  alignItems: 'center',
  color: 'var(--tf-text)',
  fontSize: 'var(--tf-fs-xs)',
  whiteSpace: 'nowrap',
};
// The left border of stacked sub-sector labels forms one guide line under the sector's arrow.
const SUB_LABEL: React.CSSProperties = {
  ...LABEL,
  boxSizing: 'border-box',
  height: 31,
  marginTop: -3,
  paddingTop: 3,
  marginLeft: 5,
  paddingLeft: 12,
  borderLeft: '1px solid var(--tf-border-strong)',
  color: 'var(--tf-muted)',
};
// The raised panel that holds an open sector and its sub-sectors.
const OPEN_GROUP: React.CSSProperties = {
  background: 'var(--tf-bg-elevated)',
  boxShadow: 'inset 0 0 0 1px var(--tf-border)',
  borderRadius: 8,
  padding: '5px 0 8px',
  margin: '5px 0',
};
const BUTTON: React.CSSProperties = {
  padding: 0,
  border: 0,
  background: 'none',
  color: 'inherit',
  font: 'inherit',
  cursor: 'pointer',
};

const NO_HISTORY = 'No score: the ETF is younger than this window, or its prices failed to load';

const Arrow: React.FC<{ open: boolean }> = ({ open }) => (
  <svg
    width="10"
    height="10"
    viewBox="0 0 24 24"
    fill="none"
    stroke="currentColor"
    strokeWidth="3"
    aria-hidden="true"
    style={{ marginRight: 7, transform: open ? 'rotate(90deg)' : undefined }}
  >
    <path d="M9 6l6 6-6 6" />
  </svg>
);

const SymbolLink: React.FC<{ symbol: string }> = ({ symbol }) => (
  <a
    href={withBase(`/stock/${encodeURIComponent(symbol)}`)}
    style={{ marginLeft: 6, color: 'var(--tf-muted)', fontSize: 'var(--tf-fs-micro)', textDecoration: 'none' }}
  >
    {symbol}
  </a>
);

const RsiCell: React.FC<{ rsi: number | null }> = ({ rsi }) => {
  const extreme = rsi == null ? null : rsi > 70 ? 'Overbought: above 70' : rsi < 30 ? 'Oversold: below 30' : null;
  return (
    <div
      role="cell"
      style={{ ...CELL, color: extreme ? 'var(--tf-amber)' : 'var(--tf-muted)', fontWeight: extreme ? 700 : 400 }}
      title={extreme ?? undefined}
    >
      {rsi == null ? '' : rsi.toFixed(0)}
    </div>
  );
};

const SectorStrengthSection: React.FC = () => {
  const theme = useTerminalStore((s) => s.theme) as Theme;
  const [data, setData] = useState<SectorStrengthPayload | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [sortBy, setSortBy] = useState('3M');
  const [open, setOpen] = useState<string[]>([]);

  useEffect(() => {
    fetch(withBase('/market-insights/api/sector-strength'))
      .then((res) => (res.ok ? res.json() : Promise.reject(new Error(`HTTP ${res.status}`))))
      .then(setData)
      .catch((err: Error) => setError(err.message));
  }, []);

  const status = error
    ? `Sector strength failed to load (${error}). Reload the page to retry.`
    : !data
      ? 'Loading sector strength...'
      : Object.values(data.benchmark.scores).every((score) => score == null)
        ? 'S&P 500 (SPY) prices failed to load, so sectors have nothing to compare with. Reload the page to retry.'
        : null;

  const leaders = (data?.sectors ?? [])
    .filter((s) => s.scores[sortBy] != null)
    .sort(byScore(sortBy))
    .slice(0, 3);

  const renderTable = ({ benchmark, sectors, korea, windows }: SectorStrengthPayload) => {
    const gap = (row: StrengthRow, w: string): number | null => {
      const score = row.scores[w];
      const market = benchmark.scores[w];
      return score == null || market == null ? null : score - market;
    };
    // The sector furthest from the S&P 500 sets full depth. Other rows beyond it are capped there.
    const depth = Object.fromEntries(
      windows.map((w) => [w, Math.max(...sectors.map((row) => Math.abs(gap(row, w) ?? 0))) || 1])
    );
    const cells = (row: StrengthRow) => (
      <>
        {windows.map((w) => {
          const diff = gap(row, w);
          return (
            <div
              role="cell"
              key={w}
              style={{ ...CELL, ...toneStyle(diff == null ? null : diff / depth[w], theme) }}
              title={
                diff == null
                  ? NO_HISTORY
                  : `${row.name}, ${w}: ${row.scores[w]?.toFixed(2)}. S&P 500: ${benchmark.scores[w]?.toFixed(2)}`
              }
            >
              {diff == null ? '' : signed(diff)}
            </div>
          );
        })}
        <RsiCell rsi={row.rsi14} />
      </>
    );
    const row = rowStyle(windows.length);
    const expandable = [...sectors, korea].filter((s) => s.subsectors.length > 0).map((s) => s.symbol);
    const allOpen = expandable.every((symbol) => open.includes(symbol));

    return (
      <div style={{ overflowX: 'auto' }}>
        <div role="table" aria-label="Sector strength against the S&P 500" style={{ display: 'grid', rowGap: 3, minWidth: 600 }}>
          <div role="row" style={row}>
            <div role="columnheader" style={{ ...LABEL, color: 'var(--tf-muted)' }}>
              <button type="button" style={BUTTON} onClick={() => setOpen(allOpen ? [] : expandable)}>
                <Arrow open={allOpen} />
                {allOpen ? 'Hide themes' : 'Show all themes'}
              </button>
            </div>
            {windows.map((w) => (
              <div key={w} role="columnheader" style={HEAD} aria-sort={sortBy === w ? 'descending' : undefined}>
                <button
                  type="button"
                  title={`Rank by ${w}`}
                  style={{ ...BUTTON, color: sortBy === w ? 'var(--tf-amber)' : 'inherit' }}
                  onClick={() => setSortBy(w)}
                >
                  {w}{sortBy === w ? ' ↓' : ''}
                </button>
              </div>
            ))}
            <div role="columnheader" style={HEAD}>RSI</div>
          </div>
          {[...[...sectors].sort(byScore(sortBy)), korea].map((sector) => {
            const isOpen = open.includes(sector.symbol);
            const toggle = () =>
              setOpen((now) =>
                now.includes(sector.symbol) ? now.filter((symbol) => symbol !== sector.symbol) : [...now, sector.symbol]
              );
            return (
              <div key={sector.symbol} role="rowgroup" style={isOpen ? OPEN_GROUP : undefined}>
                <div role="row" style={row}>
                  <div role="rowheader" style={{ ...LABEL, fontWeight: 600 }}>
                    {sector.subsectors.length > 0 ? (
                      <button type="button" style={BUTTON} aria-expanded={isOpen} onClick={toggle}>
                        <Arrow open={isOpen} />
                        {sector.name}
                      </button>
                    ) : (
                      <span style={{ paddingLeft: 17 }}>{sector.name}</span>
                    )}
                    <SymbolLink symbol={sector.symbol} />
                  </div>
                  {cells(sector)}
                </div>
                {isOpen
                  ? [...sector.subsectors].sort(byScore(sortBy)).map((sub) => (
                      <div key={sub.symbol} role="row" style={{ ...row, paddingTop: 3 }}>
                        <div role="rowheader" style={SUB_LABEL}>
                          {sub.name}
                          <SymbolLink symbol={sub.symbol} />
                        </div>
                        {cells(sub)}
                      </div>
                    ))
                  : null}
              </div>
            );
          })}
        </div>
      </div>
    );
  };

  return (
    <div style={{ display: 'grid', flex: '1.2 1 0', minWidth: 'min(100%, 626px)' }}>
      <InsightCard
        title="Sector Strength"
        collapseKey="insights-sector-strength"
        defaultOpen
        foldedSubtitle={leaders.length > 0 ? `${sortBy} leaders: ${leaders.map((s) => s.name).join(', ')}.` : undefined}
        subtitle={`Return ÷ volatility, minus the S&P 500's. Green is ahead, red is behind.${data?.asOf ? ` As of ${data.asOf}.` : ''}`}
      >
        {status ? (
          <div style={{ fontSize: 'var(--tf-fs-base)', color: 'var(--tf-muted)', padding: 12 }}>{status}</div>
        ) : data ? (
          renderTable(data)
        ) : null}
      </InsightCard>
    </div>
  );
};

export default SectorStrengthSection;
