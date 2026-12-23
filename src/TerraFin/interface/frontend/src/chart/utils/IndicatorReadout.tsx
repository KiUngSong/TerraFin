import React, { useImperativeHandle, useMemo, useState } from 'react';
import { FONT_FAMILY } from '../constants';
import type { ChartSeries, LinePoint } from '../types';
import { getIndicatorLabel, getIndicatorOrder } from './IndicatorSelector';

export interface IndicatorReadoutHandle {
  /** Bar under the cursor, or null for the latest bar. */
  setHoverTime: (time: string | null) => void;
}

interface IndicatorReadoutProps {
  series: ChartSeries[];
  /** Slope line of the only indicator on the chart, while d/dt is on. */
  slope: ChartSeries | null;
  slopeUnit: string;
  left: number;
}

type ReadoutPoint = LinePoint & { color?: string };
type ReadoutLine = { item: ChartSeries; byTime: Map<string, ReadoutPoint> };

const toLine = (item: ChartSeries): ReadoutLine => ({
  item,
  byTime: new Map((item.data as ReadoutPoint[]).map((p) => [p.time, p])),
});

function formatValue(value: number, signed = false): string {
  const digits = Math.abs(value) < 1 ? 3 : 2;
  return value.toLocaleString('en-US', {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
    signDisplay: signed ? 'exceptZero' : 'auto',
  });
}

const Value: React.FC<{ color: string; children: React.ReactNode }> = ({ color, children }) => (
  <span style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
    <span style={{ width: 8, height: 3, borderRadius: 1, background: color }} />
    <span>{children}</span>
  </span>
);

const IndicatorReadout = React.forwardRef<IndicatorReadoutHandle, IndicatorReadoutProps>(
  ({ series, slope, slopeUnit, left }, ref) => {
    const [hoverTime, setHoverTime] = useState<string | null>(null);
    useImperativeHandle(ref, () => ({ setHoverTime }), []);

    const rows = useMemo(() => {
      const groups = new Map<string, ReadoutLine[]>();
      for (const item of series) {
        if (!item.indicatorGroup || item.data.length === 0) continue;
        groups.set(item.indicatorGroup, [...(groups.get(item.indicatorGroup) ?? []), toLine(item)]);
      }
      return Array.from(groups).sort(([a], [b]) => getIndicatorOrder(a) - getIndicatorOrder(b));
    }, [series]);
    const slopeLine = useMemo(() => (slope ? toLine(slope) : null), [slope]);

    if (rows.length === 0) return null;

    return (
      <div
        style={{
          position: 'absolute',
          top: 6,
          left,
          zIndex: 3,
          display: 'flex',
          flexDirection: 'column',
          alignItems: 'flex-start',
          gap: 1,
          pointerEvents: 'none',
          fontFamily: FONT_FAMILY,
          fontSize: 'var(--tf-fs-xs)',
          fontVariantNumeric: 'tabular-nums',
          lineHeight: 1.5,
          color: 'var(--tf-text)',
        }}
      >
        {rows.map(([group, lines]) => {
          const time = hoverTime ?? lines[0].item.data[lines[0].item.data.length - 1].time;
          const slopePoint = slopeLine?.byTime.get(time);
          return (
            <div
              key={group}
              style={{
                display: 'flex',
                alignItems: 'center',
                gap: 8,
                padding: '0 6px',
                borderRadius: 'var(--tf-radius)',
                background: 'color-mix(in srgb, var(--tf-bg-pane) 78%, transparent)',
                whiteSpace: 'nowrap',
              }}
            >
              <span style={{ color: 'var(--tf-muted)' }}>{getIndicatorLabel(group)}</span>
              {lines.map(({ item, byTime }) => {
                const point = byTime.get(time);
                return (
                  <Value key={item.id} color={point?.color ?? item.color ?? '#888'}>
                    {point ? formatValue(point.value) : '–'}
                  </Value>
                );
              })}
              {slopeLine && (
                <Value color={slopeLine.item.color ?? '#888'}>
                  {slopePoint ? `${formatValue(slopePoint.value, true)}${slopeUnit}` : '–'}
                </Value>
              )}
            </div>
          );
        })}
      </div>
    );
  }
);

IndicatorReadout.displayName = 'IndicatorReadout';

export default React.memo(IndicatorReadout);
