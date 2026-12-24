import React, { useEffect, useState } from 'react';
import InsightCard from '../../terminal/components/InsightCard';
import { withBase } from '../../shared/basePath';

interface Day {
  date: string;
  count: number;
}

interface NewHighsGroup {
  name: string;
  count: number;
  members: number;
  subIndustries: Array<{ tickers: string[] }>;
}

interface NewHighsPayload {
  basketSize: number;
  days: Day[];
  history: Day[];
  sectors: NewHighsGroup[];
}

const BAR_SESSIONS = 60;
// Fewer days than this is the panel's last sessions alone, not a year.
const YEAR_SESSIONS = 200;
const TICKER_LIMIT = 12;
const CHART = { width: 360, height: 120 };
const BAR_COLOR = '#3987e5';

const NOTE: React.CSSProperties = { fontSize: 'var(--tf-fs-xs)', color: 'var(--tf-muted)' };

const shortDate = (iso: string) =>
  new Date(`${iso}T00:00:00`).toLocaleDateString('en-US', { month: 'short', day: 'numeric' });

const DailyBars: React.FC<{ days: Day[]; average: number | null; active: number; onActive: (i: number | null) => void }> = ({
  days,
  average,
  active,
  onActive,
}) => {
  const top = Math.max(...days.map((d) => d.count), average ?? 0, 1);
  const y = (count: number) => CHART.height - (count / top) * CHART.height;
  const slot = CHART.width / days.length;
  return (
    <svg
      viewBox={`0 0 ${CHART.width} ${CHART.height}`}
      preserveAspectRatio="none"
      role="img"
      aria-label={`New 52-week highs per day, last ${days.length} sessions. ${shortDate(days[active].date)}: ${days[active].count}`}
      style={{ display: 'block', width: '100%', height: CHART.height }}
      tabIndex={0}
      onKeyDown={(event) => {
        const step = event.key === 'ArrowLeft' ? -1 : event.key === 'ArrowRight' ? 1 : 0;
        if (step === 0) return;
        event.preventDefault();
        onActive(Math.min(Math.max(active + step, 0), days.length - 1));
      }}
      onBlur={() => onActive(null)}
      onMouseLeave={() => onActive(null)}
    >
      {days.map((d, i) => (
        <g key={d.date} onMouseEnter={() => onActive(i)}>
          <rect x={i * slot} y={0} width={slot} height={CHART.height} fill="transparent" />
          <rect
            x={i * slot + slot * 0.15}
            y={Math.min(y(d.count), CHART.height - 1)}
            width={slot * 0.7}
            height={Math.max(CHART.height - y(d.count), 1)}
            fill={i === active ? 'var(--tf-text-strong)' : BAR_COLOR}
          />
        </g>
      ))}
      {average != null ? (
        <line
          x1={0}
          x2={CHART.width}
          y1={y(average)}
          y2={y(average)}
          stroke="var(--tf-muted)"
          strokeDasharray="4 4"
          vectorEffect="non-scaling-stroke"
          pointerEvents="none"
        />
      ) : null}
    </svg>
  );
};

const SectorHighs: React.FC<{ group: NewHighsGroup }> = ({ group }) => {
  const [showAll, setShowAll] = useState(false);
  const tickers = group.subIndustries.flatMap((sub) => sub.tickers).sort();
  const shown = showAll ? tickers : tickers.slice(0, TICKER_LIMIT);
  return (
    <div style={{ display: 'grid', gridTemplateColumns: '130px minmax(0, 1fr) auto', gap: 10, alignItems: 'baseline' }}>
      <span style={{ fontSize: 'var(--tf-fs-xs)', color: 'var(--tf-text)' }}>{group.name}</span>
      <span style={{ display: 'flex', flexWrap: 'wrap', gap: '2px 10px', fontSize: 'var(--tf-fs-xs)' }}>
        {shown.map((ticker) => (
          <a
            key={ticker}
            href={withBase(`/stock/${encodeURIComponent(ticker)}`)}
            style={{ color: 'var(--tf-amber)', textDecoration: 'none' }}
          >
            {ticker}
          </a>
        ))}
        {tickers.length > shown.length ? (
          <button
            type="button"
            onClick={() => setShowAll(true)}
            style={{ ...NOTE, padding: 0, border: 0, background: 'none', cursor: 'pointer' }}
          >
            +{tickers.length - shown.length} more
          </button>
        ) : null}
      </span>
      <span style={{ ...NOTE, fontVariantNumeric: 'tabular-nums' }}>
        {group.count} of {group.members}
      </span>
    </div>
  );
};

const NewHighsSection: React.FC = () => {
  const [data, setData] = useState<NewHighsPayload | null>(null);
  const [hovered, setHovered] = useState<number | null>(null);

  useEffect(() => {
    fetch(withBase('/market-insights/api/new-highs'))
      .then((res) => (res.ok ? res.json() : Promise.reject(new Error(`HTTP ${res.status}`))))
      .then(setData)
      .catch(() => setData(null));
  }, []);

  // Read-if-present: without private-source counts the card does not exist.
  if (!data || data.history.length === 0) return null;

  const average =
    data.history.length >= YEAR_SESSIONS
      ? data.history.reduce((sum, d) => sum + d.count, 0) / data.history.length
      : null;
  const bars = data.history.slice(-BAR_SESSIONS);
  const active = hovered ?? bars.length - 1;
  const day = bars[active];
  const withHighs = data.sectors.filter((s) => s.count > 0).sort((a, b) => b.count - a.count);
  const without = data.sectors.filter((s) => s.count === 0).map((s) => s.name);
  const last = bars[bars.length - 1];

  return (
    <div style={{ display: 'grid', flex: '1 1 0', minWidth: 0 }}>
      <InsightCard
        title="52-Week Highs"
        subtitle="S&P 500 stocks at a new high each day."
        foldedSubtitle={`${last.count} of ${data.basketSize} stocks on ${shortDate(last.date)}.${average != null ? ` 1-year average: ${average.toFixed(0)} a day.` : ''}`}
        collapseKey="insights-new-highs"
        defaultOpen
      >
        <div style={{ display: 'grid', gap: 14 }}>
          <div style={{ display: 'flex', alignItems: 'flex-end', justifyContent: 'space-between', gap: 12 }}>
            <div>
              <div style={{ fontSize: 'var(--tf-fs-xl)', fontWeight: 700, lineHeight: 1.1, color: 'var(--tf-text-strong)' }}>
                {day.count}
              </div>
              <div style={NOTE}>
                of {data.basketSize} stocks, {shortDate(day.date)}
              </div>
            </div>
            {average != null ? (
              <div style={{ ...NOTE, textAlign: 'right' }}>
                <div style={{ fontSize: 'var(--tf-fs-md)', fontWeight: 600, color: 'var(--tf-text)' }}>{average.toFixed(0)}</div>
                1-year daily average (dashed)
              </div>
            ) : null}
          </div>

          <div>
            <DailyBars days={bars} average={average} active={active} onActive={setHovered} />
            <div style={{ ...NOTE, display: 'flex', justifyContent: 'space-between', marginTop: 4 }}>
              <span>{shortDate(bars[0].date)}</span>
              <a href={withBase('/market-insights?ticker=52-Week%20Highs')} style={{ color: 'var(--tf-amber)', textDecoration: 'none' }}>
                Full history
              </a>
              <span>{shortDate(last.date)}</span>
            </div>
          </div>

          <div style={{ display: 'grid', gap: 9, borderTop: '1px solid var(--tf-border)', paddingTop: 12 }}>
            <div style={NOTE}>New highs in the last {data.days.length} sessions</div>
            {withHighs.map((group) => (
              <SectorHighs key={group.name} group={group} />
            ))}
            {without.length > 0 ? <div style={NOTE}>None in {without.join(', ')}.</div> : null}
          </div>
        </div>
      </InsightCard>
    </div>
  );
};

export default NewHighsSection;
