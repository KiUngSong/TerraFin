import React from 'react';
import { publishAgentViewContext, clearAgentViewContextSource } from '../../agent/viewContext';
import type { DartFilingRow, TocEntry } from '../useStockData';
import { useDartFilingDocument, useDartFilings } from '../useStockData';
import FilingMarkdown from './FilingMarkdown';
import {
  accordionStyle, chevronStyle, dimStyle, edgarLinkStyle, edgarPillStyle, errorStyle, excerptForAgent,
  filingListStyle, filingRowStyle, formLabelStyle, formRowStyle, headerBadgeStyle, headerLeftStyle,
  headerTitleStyle, itemCardStyle, itemHeaderStyle, itemsWrapStyle, partCardStyle, partHeaderStyle,
  pickerHintStyle, readerHeaderStyle, readerWrapStyle, rootStyle, sectionBodyStyle, selectStyle, sliceSection,
} from './SecFilings';
import { appPath } from '../../shared/basePath';

interface Props {
  ticker: string;
  // Fired when the ticker has no DART company or the server has no OpenDART key; the parent hides the card.
  onUnavailable?: () => void;
}

interface ReportGroup {
  part: TocEntry;
  items: TocEntry[];
}

// A part (I. 회사의 개요) holds its numbered items (1. 회사의 개요). A part with its own text before the first item,
// or with no items, also lists itself as an item so that text stays readable.
function groupToc(toc: TocEntry[], markdown: string): ReportGroup[] {
  const groups: ReportGroup[] = [];
  toc.forEach((entry, i) => {
    if (entry.level >= 3 && groups.length > 0) {
      groups[groups.length - 1].items.push(entry);
    } else {
      const next = toc[i + 1];
      const hasItems = Boolean(next && next.level >= 3);
      const hasText = sliceSection(markdown, entry, next).length > 0;
      groups.push({ part: entry, items: !hasItems || hasText ? [entry] : [] });
    }
  });
  return groups;
}

const DartFilings: React.FC<Props> = ({ ticker, onUnavailable }) => {
  const { data: filingsList, loading: listLoading, error: listError } = useDartFilings(ticker);

  React.useEffect(() => {
    if (listError === '404') onUnavailable?.();
  }, [listError, onUnavailable]);

  const [selectedReport, setSelectedReport] = React.useState<string | null>(null);
  React.useEffect(() => {
    setSelectedReport(filingsList?.reports[0] ?? null);
  }, [filingsList]);

  const filteredFilings = React.useMemo<DartFilingRow[]>(
    () => (filingsList && selectedReport ? filingsList.filings.filter((f) => f.report === selectedReport) : []),
    [filingsList, selectedReport],
  );

  const [selectedRceptNo, setSelectedRceptNo] = React.useState<string | null>(null);
  React.useEffect(() => {
    setSelectedRceptNo(null);
  }, [selectedReport, ticker]);

  const selectedFiling = React.useMemo<DartFilingRow | null>(
    () => filteredFilings.find((f) => f.rceptNo === selectedRceptNo) ?? null,
    [filteredFilings, selectedRceptNo],
  );

  const { data: filingDoc, loading: docLoading, error: docError } = useDartFilingDocument(
    ticker,
    selectedFiling?.rceptNo ?? null,
  );

  const groups = React.useMemo(() => (filingDoc ? groupToc(filingDoc.toc, filingDoc.markdown) : []), [filingDoc]);

  const [openParts, setOpenParts] = React.useState<Set<string>>(new Set());
  const [openItems, setOpenItems] = React.useState<Set<string>>(new Set());
  React.useEffect(() => {
    setOpenParts(new Set(groups.map((g) => g.part.slug)));
    const first = groups.flatMap((g) => g.items.filter((it) => it !== g.part))[0];
    setOpenItems(first ? new Set([first.slug]) : new Set());
  }, [groups]);

  const toggle = (setter: React.Dispatch<React.SetStateAction<Set<string>>>, key: string) => {
    setter((prev) => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  };

  const visibleItems = React.useMemo(() => groups.flatMap((g) => g.items), [groups]);
  const focusedSlug = openItems.size > 0 ? visibleItems.find((e) => openItems.has(e.slug))?.slug : undefined;

  React.useEffect(() => {
    if (!selectedFiling || !filingDoc || !focusedSlug) return;
    const entry = visibleItems.find((e) => e.slug === focusedSlug);
    if (!entry) return;
    const body = sliceSection(filingDoc.markdown, entry, filingDoc.toc[filingDoc.toc.indexOf(entry) + 1]);

    void publishAgentViewContext({
      source: 'dart-filings',
      scope: 'panel',
      route: appPath(),
      pageType: 'stock',
      title: `${ticker} ${selectedFiling.reportName} — ${entry.text}`,
      summary: `Viewing ${selectedFiling.reportName} (filed ${selectedFiling.filingDate}), section "${entry.text}".`,
      selection: {
        ticker,
        // Matches the rcept_no and section parameters of dart_filing_section.
        rceptNo: selectedFiling.rceptNo,
        report: selectedFiling.reportName,
        filingDate: selectedFiling.filingDate,
        sectionSlug: entry.slug,
        sectionTitle: entry.text,
        sectionExcerpt: excerptForAgent(body),
        documentUrl: filingDoc.documentUrl,
      },
      entities: [
        { kind: 'ticker', id: ticker, label: ticker },
        { kind: 'dart-filing', id: selectedFiling.rceptNo, label: `${selectedFiling.reportName} ${selectedFiling.filingDate}` },
      ],
      metadata: { source: 'dart-filings' },
    });
    return () => {
      void clearAgentViewContextSource('dart-filings');
    };
  }, [filingDoc, focusedSlug, selectedFiling, ticker, visibleItems]);

  if (listError === '404') return null;

  return (
    <div style={rootStyle}>
      {listLoading && !filingsList ? (
        <div style={dimStyle}>Loading filings…</div>
      ) : listError ? (
        <div style={errorStyle}>Could not load filings: {listError}</div>
      ) : !filingsList || filingsList.filings.length === 0 ? (
        <div style={dimStyle}>No DART filings found for {ticker}.</div>
      ) : (
        <>
          <div style={formRowStyle}>
            <label htmlFor="dart-report" style={formLabelStyle}>Report</label>
            <select
              id="dart-report"
              value={selectedReport ?? ''}
              onChange={(e) => setSelectedReport(e.target.value || null)}
              style={selectStyle}
            >
              {filingsList.reports.map((r) => (<option key={r} value={r}>{r}</option>))}
            </select>
            <span style={dimStyle}>{filteredFilings.length} filing{filteredFilings.length === 1 ? '' : 's'}</span>
          </div>

          <div style={filingListStyle}>
            {filteredFilings.map((row) => {
              const isSelected = row.rceptNo === selectedRceptNo;
              const pick = () => setSelectedRceptNo(isSelected ? null : row.rceptNo);
              return (
                <div
                  key={row.rceptNo}
                  style={filingRowStyle(isSelected)}
                  onClick={pick}
                  role="button"
                  tabIndex={0}
                  onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') pick(); }}
                >
                  <div style={{ flex: 1, minWidth: 0 }}>
                    <div style={{ fontSize: 'var(--tf-fs-base)', fontWeight: 700, color: 'var(--tf-text-strong)' }}>{row.reportName}</div>
                    <div style={{ fontSize: 'var(--tf-fs-xs)', color: 'var(--tf-muted)' }}>
                      Filed {row.filingDate}{row.period ? ` · Period ${row.period}` : ''}
                    </div>
                  </div>
                  <a
                    href={row.documentUrl}
                    target="_blank"
                    rel="noopener noreferrer"
                    onClick={(e) => e.stopPropagation()}
                    style={edgarLinkStyle}
                  >View on DART ↗</a>
                </div>
              );
            })}
          </div>

          {selectedFiling ? (
            <div style={readerWrapStyle}>
              <div style={readerHeaderStyle}>
                <div style={{ flex: 1, minWidth: 0, fontSize: 'var(--tf-fs-md)', fontWeight: 700, color: 'var(--tf-text-strong)' }}>
                  {selectedFiling.reportName} · Filed {selectedFiling.filingDate}
                </div>
                <a href={selectedFiling.documentUrl} target="_blank" rel="noopener noreferrer" style={edgarPillStyle}>
                  View source on DART ↗
                </a>
              </div>

              {docLoading ? (
                <div style={dimStyle}>Loading filing…</div>
              ) : docError ? (
                <div style={errorStyle}>Could not load filing: {docError}</div>
              ) : filingDoc ? (
                groups.length === 0 ? (
                  <div style={dimStyle}>Filing has no sections to navigate. Open on DART for the raw document.</div>
                ) : (
                  <div style={accordionStyle}>
                    {groups.map((group) => {
                      const key = group.part.slug;
                      const partOpen = openParts.has(key);
                      const totalChars = group.items.reduce((acc, it) => acc + it.charCount, 0);
                      return (
                        <div key={key} style={partCardStyle}>
                          <button
                            type="button"
                            onClick={() => toggle(setOpenParts, key)}
                            aria-expanded={partOpen}
                            style={partHeaderStyle(partOpen)}
                          >
                            <span style={headerLeftStyle(10)}>
                              <span style={chevronStyle(partOpen)}>▸</span>
                              <span style={headerTitleStyle(14, 800, 'var(--tf-text-strong)')}>{group.part.text}</span>
                            </span>
                            <span style={headerBadgeStyle}>
                              {group.items.length} item{group.items.length === 1 ? '' : 's'} · {totalChars.toLocaleString()} chars
                            </span>
                          </button>
                          {partOpen ? (
                            <div style={itemsWrapStyle}>
                              {group.items.map((entry) => {
                                const next = filingDoc.toc[filingDoc.toc.indexOf(entry) + 1];
                                const itemOpen = openItems.has(entry.slug);
                                return (
                                  <div key={entry.slug} style={itemCardStyle}>
                                    <button
                                      type="button"
                                      onClick={() => toggle(setOpenItems, entry.slug)}
                                      aria-expanded={itemOpen}
                                      style={itemHeaderStyle(itemOpen)}
                                    >
                                      <span style={headerLeftStyle(8)}>
                                        <span style={chevronStyle(itemOpen)}>▸</span>
                                        <span style={headerTitleStyle(13, 700, 'var(--tf-text)')}>{entry.text}</span>
                                      </span>
                                      <span style={headerBadgeStyle}>{entry.charCount.toLocaleString()} chars</span>
                                    </button>
                                    {itemOpen ? (
                                      <div style={sectionBodyStyle}>
                                        <FilingMarkdown markdown={sliceSection(filingDoc.markdown, entry, next)} />
                                      </div>
                                    ) : null}
                                  </div>
                                );
                              })}
                            </div>
                          ) : null}
                        </div>
                      );
                    })}
                  </div>
                )
              ) : null}
            </div>
          ) : (
            <div style={pickerHintStyle}>Select a filing above to read it with a collapsible section-by-section view.</div>
          )}
        </>
      )}
    </div>
  );
};

export default DartFilings;
