import Plot from './plotly';
import type { EquityPoint } from '../api/client';
import { useIsMobile } from '../hooks/useResponsive';

interface DrawdownChartProps {
  data: EquityPoint[];
}

function computeDrawdown(data: EquityPoint[]): { dates: string[]; values: number[] } {
  const dates: string[] = [];
  const values: number[] = [];
  let peak = -Infinity;

  for (const p of data) {
    if (p.value > peak) peak = p.value;
    dates.push(p.date);
    values.push(((p.value - peak) / peak) * 100);
  }
  return { dates, values };
}

export default function DrawdownChart({ data }: DrawdownChartProps) {
  const isMobile = useIsMobile();
  if (!data.length) return null;

  const dd = computeDrawdown(data);

  return (
    <Plot
      data={[
        {
          x: dd.dates,
          y: dd.values,
          type: 'scatter',
          mode: 'lines',
          fill: 'tozeroy',
          fillcolor: 'rgba(245, 34, 45, 0.15)',
          line: { color: '#f5222d', width: 1 },
          name: '回撤',
        },
      ]}
      layout={{
        title: { text: '回撤' },
        xaxis: { title: { text: '日期' } },
        yaxis: { title: { text: '回撤 %' }, ticksuffix: '%' },
        margin: { l: 60, r: 20, t: 40, b: 40 },
        hovermode: 'x unified',
      }}
      config={{ responsive: true, displayModeBar: false }}
      useResizeHandler
      style={{ width: '100%', height: isMobile ? 200 : 250 }}
    />
  );
}
