import React, { useEffect, useMemo, useRef, useState } from 'react';
import { isKoreanQuery, localPrefixMatch, useTickerRegistry, type LocalHit } from './useTickerRegistry';
import InfoHint from '../dcf/InfoHint';
import { withBase } from './basePath';

interface SearchHit extends LocalHit {
  type?: string;
}

interface YahooStock {
  symbol: string;
  name: string;
  exchange: string;
  type: string;
}

export interface TickerSearchInputProps {
  value: string;
  onChange: (value: string) => void;
  onSelect: (hit: SearchHit) => void;
  onSubmit?: () => void;
  placeholder?: string;
  disabled?: boolean;
  readOnly?: boolean;
  ariaLabel?: string;
  inputStyle?: React.CSSProperties;
}

const DEBOUNCE_MS = 200;

interface BackendIndicator {
  symbol: string;
  name: string;
  group: string;
}

const TickerSearchInput: React.FC<TickerSearchInputProps> = ({
  value, onChange, onSelect, onSubmit, placeholder, disabled, readOnly, ariaLabel, inputStyle,
}) => {
  const registry = useTickerRegistry();
  const [yahooStocks, setYahooStocks] = useState<YahooStock[]>([]);
  const [backendIndicators, setBackendIndicators] = useState<BackendIndicator[]>([]);
  const [loading, setLoading] = useState(false);
  const [open, setOpen] = useState(false);
  const [activeIdx, setActiveIdx] = useState(-1);
  const wrapperRef = useRef<HTMLDivElement>(null);
  const abortRef = useRef<AbortController | null>(null);

  // Local-first matches (no network) — pre-normalized registry makes this ~10× faster
  const local = useMemo(() => {
    if (!registry) return { hits: [] as LocalHit[], translated: null as string | null };
    return localPrefixMatch(value, registry, 8);
  }, [value, registry]);

  // Backend search for stocks (Yahoo proxy) and indicators not yet in local registry
  useEffect(() => {
    const q = value.trim();
    if (!q || isKoreanQuery(q)) {
      abortRef.current?.abort();
      setYahooStocks([]);
      setBackendIndicators([]);
      setLoading(false);
      return;
    }
    const timer = setTimeout(async () => {
      abortRef.current?.abort();
      const controller = new AbortController();
      abortRef.current = controller;
      setLoading(true);
      try {
        const resp = await fetch(withBase(`/api/ticker-search?q=${encodeURIComponent(q)}`), { signal: controller.signal });
        if (!resp.ok) { setLoading(false); return; }
        const data = await resp.json();
        setYahooStocks(data.stocks || []);
        setBackendIndicators(data.indicators || []);
      } catch (e) {
        if ((e as Error).name !== 'AbortError') {
          setYahooStocks([]);
          setBackendIndicators([]);
        }
      } finally {
        if (abortRef.current === controller) setLoading(false);
      }
    }, DEBOUNCE_MS);
    return () => clearTimeout(timer);
  }, [value]);

  useEffect(() => {
    setActiveIdx(-1);
  }, [value]);

  useEffect(() => {
    const handler = (e: MouseEvent) => {
      if (wrapperRef.current && !wrapperRef.current.contains(e.target as Node)) {
        setOpen(false);
      }
    };
    document.addEventListener('mousedown', handler);
    return () => document.removeEventListener('mousedown', handler);
  }, []);

  const hits: SearchHit[] = useMemo(() => {
    const known = new Set(local.hits.map((h) => h.symbol));
    const remoteInds: SearchHit[] = backendIndicators
      .filter((i) => !known.has(i.symbol))
      .map((i) => ({ symbol: i.symbol, name: i.name, group: i.group, category: 'indicator' as const }));
    remoteInds.forEach((i) => known.add(i.symbol));
    const yahooHits: SearchHit[] = yahooStocks
      .filter((s) => !known.has(s.symbol))
      .map((s) => ({ symbol: s.symbol, name: s.name, exchange: s.exchange, type: s.type, category: 'stock' as const }));
    return [...local.hits, ...remoteInds, ...yahooHits];
  }, [local.hits, backendIndicators, yahooStocks]);

  const handleSelect = (hit: SearchHit) => {
    onSelect(hit);
    setOpen(false);
  };

  const handleKey = (e: React.KeyboardEvent<HTMLInputElement>) => {
    if (e.key === 'ArrowDown') {
      e.preventDefault();
      if (hits.length === 0) return;
      setOpen(true);
      setActiveIdx((idx) => (idx + 1) % hits.length);
    } else if (e.key === 'ArrowUp') {
      e.preventDefault();
      if (hits.length === 0) return;
      setOpen(true);
      setActiveIdx((idx) => (idx <= 0 ? hits.length - 1 : idx - 1));
    } else if (e.key === 'Enter') {
      if (open && activeIdx >= 0 && hits[activeIdx]) {
        e.preventDefault();
        handleSelect(hits[activeIdx]);
      } else if (hits.length > 0) {
        const top = hits[0];
        if (local.translated || top.symbol.toLowerCase() !== value.trim().toLowerCase()) {
          e.preventDefault();
          handleSelect(top);
          return;
        }
        if (onSubmit) onSubmit();
      } else if (onSubmit) {
        onSubmit();
      }
    } else if (e.key === 'Escape') {
      setOpen(false);
    }
  };

  const showDropdown = !readOnly && open && (hits.length > 0 || loading);

  return (
    <div ref={wrapperRef} style={{ position: 'relative', width: '100%' }}>
      <input
        type="text"
        value={value}
        onChange={(e) => { onChange(e.target.value); setOpen(true); }}
        onFocus={() => { if (hits.length > 0 || loading) setOpen(true); }}
        onKeyDown={readOnly ? undefined : handleKey}
        placeholder={placeholder}
        aria-label={ariaLabel}
        disabled={disabled}
        readOnly={readOnly}
        autoComplete="off"
        style={inputStyle}
      />
      {showDropdown && (
        <ul style={dropdownStyle}>
          {local.translated && (
            <li style={translatedRowStyle}>
              Korean → <strong>{local.translated}</strong>
            </li>
          )}
          {hits.length > 0 && renderGrouped(hits, activeIdx, handleSelect)}
          {loading && hits.length === 0 && (
            <li style={loadingRowStyle}>Searching…</li>
          )}
        </ul>
      )}
    </div>
  );
};

function renderGrouped(
  hits: SearchHit[],
  activeIdx: number,
  onSelect: (h: SearchHit) => void,
) {
  const indicators = hits.filter((h) => h.category === 'indicator');
  const stocks = hits.filter((h) => h.category === 'stock');
  const out: React.ReactNode[] = [];
  let idx = 0;
  if (indicators.length > 0) {
    out.push(<li key="hdr-i" style={headerStyle}>Indicators</li>);
    indicators.forEach((h) => {
      const i = idx++;
      out.push(
        <li key={`i-${h.symbol}`} style={indicatorRowStyle}>
          <button
            type="button"
            onMouseDown={(e) => { e.preventDefault(); onSelect(h); }}
            style={{ ...itemStyle(i === activeIdx), flex: 1, width: 'auto', minWidth: 0 }}
          >
            <span style={symbolStyle}>{h.symbol}</span>
            {h.name && h.name !== h.symbol && <span style={nameStyle}>{h.name}</span>}
            {h.group && <span style={badgeStyle}>{h.group}</span>}
          </button>
          {h.name && h.name !== h.symbol && <InfoHint text={h.name} compact />}
        </li>,
      );
    });
  }
  if (stocks.length > 0) {
    out.push(<li key="hdr-s" style={headerStyle}>Stocks</li>);
    stocks.forEach((h) => {
      const i = idx++;
      out.push(
        <li key={`s-${h.symbol}`}>
          <button type="button" onMouseDown={(e) => { e.preventDefault(); onSelect(h); }} style={itemStyle(i === activeIdx)}>
            <span style={symbolStyle}>{h.symbol}</span>
            <span style={nameStyle}>{h.name}</span>
            {h.exchange && <span style={badgeStyle}>{h.exchange}</span>}
          </button>
        </li>,
      );
    });
  }
  return out;
}

const dropdownStyle: React.CSSProperties = {
  position: 'absolute',
  top: 'calc(100% + 4px)',
  left: 0,
  right: 0,
  background: 'var(--tf-bg-elevated)',
  border: '1px solid var(--tf-border-strong)',
  borderRadius: 10,
  margin: 0,
  padding: 4,
  listStyle: 'none',
  boxShadow: '0 8px 20px rgba(15, 23, 42, 0.10)',
  minWidth: 340,          // widen beyond the narrow input so names/badges don't clip
  maxHeight: 320,
  overflowY: 'auto',
  zIndex: 50,
};

const indicatorRowStyle: React.CSSProperties = {
  display: 'flex',
  alignItems: 'center',
  gap: 4,
  paddingRight: 8,
};

const headerStyle: React.CSSProperties = {
  padding: '6px 10px 4px',
  fontSize: 'var(--tf-fs-xs)',
  fontWeight: 600,
  textTransform: 'uppercase',
  letterSpacing: 0.6,
  color: 'var(--tf-muted)',
};

const itemStyle = (active: boolean): React.CSSProperties => ({
  width: '100%',
  textAlign: 'left',
  padding: '8px 10px',
  fontSize: 'var(--tf-fs-base)',
  border: 'none',
  borderRadius: 6,
  background: active ? 'var(--tf-bg-hover)' : 'transparent',
  boxShadow: active ? 'inset 2px 0 0 var(--tf-amber)' : 'none',
  color: 'var(--tf-text-strong)',
  cursor: 'pointer',
  outline: 'none',
  display: 'flex',
  alignItems: 'center',
  gap: 8,
});

const symbolStyle: React.CSSProperties = {
  fontWeight: 600,
  whiteSpace: 'nowrap',   // keep the indicator/ticker name on one line
  flexShrink: 0,
};

const nameStyle: React.CSSProperties = {
  color: 'var(--tf-muted)',
  fontSize: 'var(--tf-fs-xs)',
  flex: 1,
  minWidth: 0,            // let the flex item shrink so ellipsis actually kicks in
  overflow: 'hidden',
  textOverflow: 'ellipsis',
  whiteSpace: 'nowrap',
};

const badgeStyle: React.CSSProperties = {
  fontSize: 'var(--tf-fs-micro)',
  color: 'var(--tf-muted)',
  background: 'transparent',
  border: '1px solid var(--tf-border-strong)',
  padding: '2px 6px',
  borderRadius: 4,
  flexShrink: 0,          // never clip the group/exchange chip
  whiteSpace: 'nowrap',
  marginLeft: 'auto',     // pin chip to the right, name fills the gap
};

const translatedRowStyle: React.CSSProperties = {
  padding: '6px 10px',
  fontSize: 'var(--tf-fs-xs)',
  color: 'var(--tf-muted)',
  background: 'var(--tf-bg)',
  borderRadius: 6,
  marginBottom: 4,
};

const loadingRowStyle: React.CSSProperties = {
  padding: '10px 12px',
  fontSize: 'var(--tf-fs-xs)',
  color: 'var(--tf-muted)',
  textAlign: 'center',
};

export default TickerSearchInput;
