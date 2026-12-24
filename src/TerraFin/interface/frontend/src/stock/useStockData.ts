import { useCallback, useEffect, useState } from 'react';
import { withBase } from '../shared/basePath';

interface CompanyInfo {
  ticker: string;
  shortName: string | null;
  sector: string | null;
  industry: string | null;
  country: string | null;
  website: string | null;
  marketCap: number | null;
  trailingPE: number | null;
  forwardPE: number | null;
  trailingEps: number | null;
  forwardEps: number | null;
  dividendYield: number | null;
  fiftyTwoWeekHigh: number | null;
  fiftyTwoWeekLow: number | null;
  currentPrice: number | null;
  previousClose: number | null;
  changePercent: number | null;
  exchange: string | null;
  beta: number | null;
  quoteType: string | null;
}

interface PricePerformance {
  return1M: number | null;
  return3M: number | null;
  offHighPct: number | null;
}

export interface EtfProfile extends PricePerformance {
  ticker: string;
  category: string | null;
  expenseRatioPct: number | null;
  totalAssets: number | null;
  yieldPct: number | null;
  asOf: string | null;
  holdingsStatus: 'top' | 'none' | 'unavailable';
  holdingsDate: string | null;
  coveragePct: number;
  holdings: (PricePerformance & { symbol: string | null; name: string; weightPct: number })[];
}

interface EarningsRecord {
  date: string;
  epsEstimate: string;
  epsReported: string;
  surprise: string;
  surprisePercent: string;
}

interface ChartPoint {
  time: string;
  open: number;
  high: number;
  low: number;
  close: number;
}

interface FilingRow {
  accession: string;
  form: string;
  filingDate: string;
  reportDate: string | null;
  primaryDocument: string;
  primaryDocDescription: string | null;
  indexUrl: string;
  documentUrl: string;
}

interface FilingsListResponse {
  ticker: string;
  cik: number;
  forms: string[];
  filings: FilingRow[];
}

interface TocEntry {
  level: number;
  text: string;
  lineIndex: number;
  slug: string;
  charCount: number;
}

interface FilingDocument {
  ticker: string;
  accession: string;
  primaryDocument: string;
  markdown: string;
  toc: TocEntry[];
  charCount: number;
  indexUrl: string;
  documentUrl: string;
}

interface DartFilingRow {
  rceptNo: string;
  report: string;
  reportName: string;
  filingDate: string;
  period: string | null;
  documentUrl: string;
}

interface DartFilingsListResponse {
  ticker: string;
  corpName: string;
  reports: string[];
  filings: DartFilingRow[];
}

interface DartFilingDocument {
  ticker: string;
  rceptNo: string;
  markdown: string;
  toc: TocEntry[];
  charCount: number;
  documentUrl: string;
}

interface FcfHistoryRow {
  year: string | null;
  fcf: number | null;
  fcfPerShare: number | null;
}

interface FcfCandidates {
  threeYearAvg: number | null;
  latestAnnual: number | null;
  ttm: number | null;
}

interface FcfRollingTtmPoint {
  asOf: string | null;
  fcfPerShare: number | null;
}

interface FcfHistoryResponse {
  ticker: string;
  sharesOutstanding: number | null;
  ttmFcfPerShare: number | null;
  ttmSource: string | null;
  candidates: FcfCandidates;
  autoSelectedSource: string | null;
  rollingTtm: FcfRollingTtmPoint[];
  sharesNote: string | null;
  history: FcfHistoryRow[];
}

export type IncomeSankeyPeriod = 'quarter' | 'annual';

export interface IncomeSankeyMetric {
  value: number | null;
  yoyPct: number | null;
}

export interface IncomeSankeyNode {
  id: string;
  label: string;
  value: number | null;
  yoyPct: number | null;
  kind: 'good' | 'bad' | 'neutral';
}

export interface IncomeSankeyLink {
  source: string;
  target: string;
  value: number;
}

export interface IncomeSankeyResponse {
  ticker: string;
  period: IncomeSankeyPeriod;
  asOf: string;
  priorAsOf: string | null;
  metrics: Record<string, IncomeSankeyMetric>;
  nodes: IncomeSankeyNode[];
  links: IncomeSankeyLink[];
}

export type { ChartPoint, CompanyInfo, DartFilingDocument, DartFilingRow, DartFilingsListResponse, EarningsRecord, FcfCandidates, FcfHistoryResponse, FcfHistoryRow, FilingDocument, FilingRow, FilingsListResponse, TocEntry };

export interface GexBucket {
  strike?: number | null;
  expiration?: string | null;
  gex_b: number;
}

export interface GexWall {
  strike: number;
  gex_b: number;
}

export interface GexPayload {
  available: boolean;
  ticker: string | null;
  spot_price: number | null;
  total_gex_b: number | null;
  regime: 'long_gamma' | 'short_gamma' | null;
  zero_gamma_strike: number | null;
  largest_call_wall: GexWall | null;
  largest_put_wall: GexWall | null;
  by_strike: GexBucket[];
  by_expiration: GexBucket[];
  lookahead_days: number | null;
  strike_window_pct: number | null;
}

export function useGex(ticker: string, enabled = true) {
  const [data, setData] = useState<GexPayload | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!ticker || !enabled) {
      setData(null);
      setError(null);
      setLoading(false);
      return;
    }
    setLoading(true);
    setError(null);
    fetch(withBase(`/stock/api/gex?ticker=${encodeURIComponent(ticker)}`))
      .then((res) => (res.ok ? res.json() : Promise.reject(new Error(`${res.status}`))))
      .then((d) => setData(d))
      .catch((e) => setError(e.message))
      .finally(() => setLoading(false));
  }, [enabled, ticker]);

  return { data, loading, error };
}

export function useCompanyInfo(ticker: string, enabled = true) {
  const [data, setData] = useState<CompanyInfo | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!ticker || !enabled) {
      setData(null);
      setError(null);
      setLoading(false);
      return;
    }
    setLoading(true);
    setError(null);
    fetch(withBase(`/stock/api/company-info?ticker=${encodeURIComponent(ticker)}`))
      .then((res) => (res.ok ? res.json() : Promise.reject(new Error(`${res.status}`))))
      .then((d) => setData(d))
      .catch((e) => setError(e.message))
      .finally(() => setLoading(false));
  }, [enabled, ticker]);

  return { data, loading, error };
}

export function useEtfProfile(ticker: string) {
  const [data, setData] = useState<EtfProfile | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    setLoading(true);
    setError(null);
    fetch(withBase(`/stock/api/etf-profile?ticker=${encodeURIComponent(ticker)}`))
      .then((res) => (res.ok ? res.json() : Promise.reject(new Error(`HTTP ${res.status}`))))
      .then((d: EtfProfile) => setData(d))
      .catch((e) => setError(e.message))
      .finally(() => setLoading(false));
  }, [ticker]);

  return { data, loading, error };
}

export function useEarnings(ticker: string, enabled = true) {
  const [data, setData] = useState<EarningsRecord[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!ticker || !enabled) {
      setData([]);
      setError(null);
      setLoading(false);
      return;
    }
    setLoading(true);
    setError(null);
    fetch(withBase(`/stock/api/earnings?ticker=${encodeURIComponent(ticker)}`))
      .then((res) => (res.ok ? res.json() : Promise.reject(new Error(`${res.status}`))))
      .then((d) => setData(d.earnings || []))
      .catch((e) => setError(e.message))
      .finally(() => setLoading(false));
  }, [enabled, ticker]);

  return { data, loading, error };
}

export function useFcfHistory(ticker: string, years = 10, enabled = true) {
  const [data, setData] = useState<FcfHistoryResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!ticker || !enabled) {
      setData(null);
      setError(null);
      setLoading(false);
      return;
    }
    setLoading(true);
    setError(null);
    fetch(withBase(`/stock/api/fcf-history?ticker=${encodeURIComponent(ticker)}&years=${years}`))
      .then((res) => (res.ok ? res.json() : Promise.reject(new Error(`${res.status}`))))
      .then((d: FcfHistoryResponse) => setData(d))
      .catch((e) => setError(e.message))
      .finally(() => setLoading(false));
  }, [enabled, ticker, years]);

  return { data, loading, error };
}

export function useIncomeSankey(
  ticker: string,
  period: IncomeSankeyPeriod = 'quarter',
  enabled = true,
) {
  const [data, setData] = useState<IncomeSankeyResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!ticker || !enabled) {
      setData(null);
      setError(null);
      setLoading(false);
      return;
    }
    setLoading(true);
    setError(null);
    // Period flip swaps the visible dataset — keep the stale frame visible
    // until the new one arrives so the card doesn't collapse mid-toggle.
    fetch(withBase(`/stock/api/income-sankey?ticker=${encodeURIComponent(ticker)}&period=${period}`))
      .then((res) => (res.ok ? res.json() : Promise.reject(new Error(`${res.status}`))))
      .then((d: IncomeSankeyResponse) => setData(d))
      .catch((e) => setError(e.message))
      .finally(() => setLoading(false));
  }, [enabled, ticker, period]);

  return { data, loading, error };
}

export function useFilings(ticker: string, enabled = true) {
  const [data, setData] = useState<FilingsListResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!ticker || !enabled) {
      setData(null);
      setError(null);
      setLoading(false);
      return;
    }
    setLoading(true);
    setError(null);
    // The server's card window, the same one the DART card uses.
    fetch(withBase(`/stock/api/filings?ticker=${encodeURIComponent(ticker)}&window=true`))
      .then((res) => (res.ok ? res.json() : Promise.reject(new Error(`${res.status}`))))
      .then((d: FilingsListResponse) => setData(d))
      .catch((e) => setError(e.message))
      .finally(() => setLoading(false));
  }, [enabled, ticker]);

  return { data, loading, error };
}

export function useFilingDocument(
  ticker: string,
  accession: string | null,
  primaryDocument: string | null,
  form: string,
  enabled = true,
) {
  const [data, setData] = useState<FilingDocument | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!enabled || !ticker || !accession || !primaryDocument) {
      setData(null);
      setError(null);
      setLoading(false);
      return;
    }
    setLoading(true);
    setError(null);
    const qs = new URLSearchParams({ ticker, accession, primaryDocument, form });
    fetch(withBase(`/stock/api/filing-document?${qs.toString()}`))
      .then((res) => (res.ok ? res.json() : Promise.reject(new Error(`${res.status}`))))
      .then((d: FilingDocument) => setData(d))
      .catch((e) => setError(e.message))
      .finally(() => setLoading(false));
  }, [accession, enabled, form, primaryDocument, ticker]);

  return { data, loading, error };
}

export function useDartFilings(ticker: string) {
  const [data, setData] = useState<DartFilingsListResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!ticker) {
      setData(null);
      setError(null);
      setLoading(false);
      return;
    }
    setLoading(true);
    setError(null);
    fetch(withBase(`/stock/api/dart-filings?ticker=${encodeURIComponent(ticker)}`))
      .then((res) => (res.ok ? res.json() : Promise.reject(new Error(`${res.status}`))))
      .then((d: DartFilingsListResponse) => setData(d))
      .catch((e) => setError(e.message))
      .finally(() => setLoading(false));
  }, [ticker]);

  return { data, loading, error };
}

export function useDartFilingDocument(ticker: string, rceptNo: string | null) {
  const [data, setData] = useState<DartFilingDocument | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!ticker || !rceptNo) {
      setData(null);
      setError(null);
      setLoading(false);
      return;
    }
    setLoading(true);
    setError(null);
    const qs = new URLSearchParams({ ticker, rceptNo });
    fetch(withBase(`/stock/api/dart-filing-document?${qs.toString()}`))
      .then((res) => (res.ok ? res.json() : Promise.reject(new Error(`${res.status}`))))
      .then((d: DartFilingDocument) => setData(d))
      .catch((e) => setError(e.message))
      .finally(() => setLoading(false));
  }, [rceptNo, ticker]);

  return { data, loading, error };
}

export function useChartOHLCV(ticker: string) {
  const [data, setData] = useState<ChartPoint[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const refetch = useCallback(() => {
    if (!ticker) return;
    setLoading(true);
    setError(null);
    fetch(withBase(`/agent/api/market-data?ticker=${encodeURIComponent(ticker)}`))
      .then((res) => (res.ok ? res.json() : Promise.reject(new Error(`${res.status}`))))
      .then((d) => setData(d.data || []))
      .catch((e) => setError(e.message))
      .finally(() => setLoading(false));
  }, [ticker]);

  useEffect(() => { refetch(); }, [refetch]);

  return { data, loading, error };
}
