import React from 'react';
import { useEtfProfile, type EtfProfile } from '../useStockData';
import { withBase } from '../../shared/basePath';

const cell: React.CSSProperties = {
  padding: '6px 8px',
  fontSize: 'var(--tf-fs-base)',
  borderBottom: '1px solid var(--tf-border)',
  textAlign: 'right',
  fontVariantNumeric: 'tabular-nums',
  whiteSpace: 'nowrap',
};
const headCell: React.CSSProperties = {
  ...cell,
  color: 'var(--tf-muted)',
  fontWeight: 600,
  fontSize: 'var(--tf-fs-xs)',
};
const nameCell: React.CSSProperties = { ...cell, textAlign: 'left', whiteSpace: 'normal' };
const muted: React.CSSProperties = { fontSize: 'var(--tf-fs-base)', color: 'var(--tf-muted)' };

const signed = (value: number | null) => (value == null ? '-' : `${value >= 0 ? '+' : '−'}${Math.abs(value).toFixed(1)}%`);

const Change: React.FC<{ value: number | null }> = ({ value }) => (
  <td style={{ ...cell, color: value == null ? 'var(--tf-muted)' : value >= 0 ? 'var(--tf-up)' : 'var(--tf-down)' }}>
    {signed(value)}
  </td>
);

const OffHigh: React.FC<{ value: number | null }> = ({ value }) => (
  <td style={cell}>{value == null ? '-' : value === 0 ? 'At high' : signed(value)}</td>
);

const fundSize = (value: number) => (value >= 1e9 ? `$${(value / 1e9).toFixed(1)}B` : `$${(value / 1e6).toFixed(0)}M`);

const facts = (profile: EtfProfile): [string, string][] => {
  const all: [string, string | null][] = [
    ['Fee', profile.expenseRatioPct == null ? null : `${profile.expenseRatioPct.toFixed(2)}% a year`],
    ['Fund size', profile.totalAssets == null ? null : fundSize(profile.totalAssets)],
    ['Yield', profile.yieldPct == null ? null : `${profile.yieldPct.toFixed(2)}%`],
    ['Category', profile.category],
  ];
  return all.filter((fact): fact is [string, string] => fact[1] != null);
};

const EtfHoldings: React.FC<{ ticker: string }> = ({ ticker }) => {
  const { data: profile, loading, error } = useEtfProfile(ticker);
  if (loading) return <div style={muted}>Loading fund holdings...</div>;
  if (error || !profile) {
    return <div style={muted}>Fund holdings failed to load ({error}). Reload the page to retry.</div>;
  }

  return (
    <div style={{ display: 'grid', gap: 12, minWidth: 0 }}>
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: '6px 24px', fontSize: 'var(--tf-fs-base)' }}>
        {facts(profile).map(([label, value]) => (
          <span key={label}>
            <span style={{ color: 'var(--tf-muted)' }}>{label} </span>
            <strong style={{ color: 'var(--tf-text-strong)' }}>{value}</strong>
          </span>
        ))}
      </div>
      {profile.holdingsStatus === 'top' ? (
        <>
          <div style={muted}>
            {profile.holdingsDate
              ? `The largest positions in the fund's SEC report for ${profile.holdingsDate}. Swaps and futures count at the full value they track.`
              : profile.holdings.length < 10 && profile.coveragePct < 95
              ? `Incomplete: the source gives only ${profile.holdings.length} of this fund's holdings, ${profile.coveragePct.toFixed(0)}% of the fund. Large positions can be missing.`
              : `The ${profile.holdings.length} largest holdings listed are ${profile.coveragePct.toFixed(0)}% of the fund.`}
            {profile.asOf
              ? ` Returns run to ${profile.asOf}.`
              : " The ETF's own price did not load, so returns are blank. Reload the page to retry."}
          </div>
          <div style={{ overflowX: 'auto' }}>
            <table style={{ width: '100%', borderCollapse: 'collapse' }}>
              <thead>
                <tr>
                  <th style={{ ...headCell, textAlign: 'left' }}>Holding</th>
                  <th style={headCell}>Weight</th>
                  <th style={headCell}>1M</th>
                  <th style={headCell}>3M</th>
                  <th style={headCell}>From 52W high</th>
                </tr>
              </thead>
              <tbody>
                <tr style={{ background: 'var(--tf-bg-elevated)', fontWeight: 700 }}>
                  <td style={nameCell}>{profile.ticker} (the ETF)</td>
                  <td style={cell} />
                  <Change value={profile.return1M} />
                  <Change value={profile.return3M} />
                  <OffHigh value={profile.offHighPct} />
                </tr>
                {profile.holdings.map((holding, index) => (
                  <tr key={index}>
                    <td style={nameCell}>
                      {holding.name}{' '}
                      {holding.symbol == null || holding.offHighPct == null ? (
                        <span style={{ color: 'var(--tf-muted)' }}>{holding.symbol}</span>
                      ) : (
                        <a
                          href={withBase(`/stock/${encodeURIComponent(holding.symbol)}`)}
                          style={{ color: 'var(--tf-amber)', textDecoration: 'none' }}
                        >
                          {holding.symbol}
                        </a>
                      )}
                    </td>
                    <td style={cell}>{holding.weightPct.toFixed(1)}%</td>
                    <Change value={holding.return1M} />
                    <Change value={holding.return3M} />
                    <OffHigh value={holding.offHighPct} />
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      ) : (
        <div style={muted}>
          {profile.holdingsStatus === 'none'
            ? 'The source lists no holdings for this fund.'
            : /\.K[SQ]$/.test(profile.ticker)
              ? 'Holdings of Korean-listed ETFs are not available.'
              : `The source gave no holdings for ${profile.ticker}. Reload the page to retry.`}
        </div>
      )}
    </div>
  );
};

export default EtfHoldings;
