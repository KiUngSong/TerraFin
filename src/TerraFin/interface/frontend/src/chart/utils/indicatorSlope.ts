/**
 * Slope (d/dt) of an indicator line: its change from one bar to the next.
 */
import type { ChartSeries, LinePoint } from '../types';

export interface IndicatorSlope {
  source: ChartSeries;
  /** Lines on the price scale use % so different prices compare. The rest use their own units. */
  percent: boolean;
  data: LinePoint[];
}

export function computeSlope(source: ChartSeries): IndicatorSlope {
  const percent = (source.priceScaleId ?? 'right') === 'right';
  const points = source.data as LinePoint[];
  const data = points.slice(1).map((point, i) => {
    const previous = points[i].value;
    return { time: point.time, value: percent ? 100 * (point.value / previous - 1) : point.value - previous };
  });
  // An average rounded to zero has no % change, and one infinite point flattens the whole line.
  return { source, percent, data: data.filter((point) => Number.isFinite(point.value)) };
}

/** Bar length read from the data, so the unit is right for any timeframe. */
export function barUnit(points: Array<{ time: string }>): string {
  const recent = points.slice(-12).map((p) => new Date(p.time).getTime() / 86_400_000);
  const gaps = recent.slice(1).map((t, i) => t - recent[i]).sort((a, b) => a - b);
  const gap = gaps[Math.floor(gaps.length / 2)] ?? 1;
  if (gap < 5) return 'day';
  if (gap < 20) return 'week';
  if (gap < 200) return 'month';
  return 'year';
}
