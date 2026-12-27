import Plot from './plotly';
import type { EquityPoint, TradeSignal } from '../api/client';
import { useIsMobile } from '../hooks/useResponsive';

export interface EquitySeries {
  label: string;
  data: EquityPoint[];
}

interface EquityChartProps {
  series: EquitySeries[];
  trades?: TradeSignal[];
}

const COLORS = ['#1890ff', '#52c41a', '#fa8c16', '#f5222d', '#722ed1', '#13c2c2'];

function findEquityValue(equityData: EquityPoint[], date: string): number | null {
  const point = equityData.find(p => p.date === date);
  if (point) return point.value;
  // Find nearest date
  let closest: EquityPoint | null = null;
  let minDiff = Infinity;
  for (const p of equityData) {
    const diff = Math.abs(new Date(p.date).getTime() - new Date(date).getTime());
    if (diff < minDiff) { minDiff = diff; closest = p; }
  }
  return closest?.value ?? null;
}

export default function EquityChart({ series, trades }: EquityChartProps) {
  const isMobile = useIsMobile();
  if (!series.length) return null;

  const traces: Plotly.Data[] = series.map((s, i) => ({
    x: s.data.map(p => p.date),
    y: s.data.map(p => p.value),
    type: 'scatter' as const,
    mode: 'lines' as const,
    name: s.label,
    line: { color: COLORS[i % COLORS.length], width: 1.5 },
  }));

  // Add buy/sell markers if trades provided
  if (trades && trades.length > 0 && series.length > 0) {
    const equityData = series[0].data;

    const buyDates: string[] = [];
    const buyValues: number[] = [];
    const buyTexts: string[] = [];
    const sellDates: string[] = [];
    const sellValues: number[] = [];
    const sellTexts: string[] = [];

    for (const t of trades) {
      const entryVal = findEquityValue(equityData, t.entry_date);
      if (entryVal !== null) {
        buyDates.push(t.entry_date);
        buyValues.push(entryVal);
        // qty/exit_price 可能为 null（拿不到成交明细时后端如实置空，不再用 0 充数）
        buyTexts.push(`买入 ${t.qty ?? '—'}股 @ $${t.entry_price}`);
      }
      const exitVal = findEquityValue(equityData, t.exit_date);
      if (exitVal !== null) {
        sellDates.push(t.exit_date);
        sellValues.push(exitVal);
        sellTexts.push(`卖出 ${t.qty ?? '—'}股 @ $${t.exit_price ?? '—'} `
          + `(${t.pnl >= 0 ? '+' : ''}${t.pnl.toFixed(2)})`);
      }
    }

    if (buyDates.length > 0) {
      traces.push({
        x: buyDates, y: buyValues, text: buyTexts,
        type: 'scatter', mode: 'markers', name: '买入',
        marker: { symbol: 'triangle-up', size: 10, color: '#3f8600' },
        hovertemplate: '%{text}<extra></extra>',
      });
    }
    if (sellDates.length > 0) {
      traces.push({
        x: sellDates, y: sellValues, text: sellTexts,
        type: 'scatter', mode: 'markers', name: '卖出',
        marker: { symbol: 'triangle-down', size: 10, color: '#cf1322' },
        hovertemplate: '%{text}<extra></extra>',
      });
    }
  }

  return (
    <Plot
      data={traces}
      layout={{
        title: { text: '收益曲线' },
        xaxis: { title: { text: '日期' } },
        yaxis: { title: { text: '组合净值' } },
        margin: { l: 60, r: 20, t: 40, b: 40 },
        legend: { orientation: 'h', y: -0.15 },
        hovermode: 'x unified',
      }}
      config={{ responsive: true, displayModeBar: false }}
      useResizeHandler
      style={{ width: '100%', height: isMobile ? 280 : 350 }}
    />
  );
}
