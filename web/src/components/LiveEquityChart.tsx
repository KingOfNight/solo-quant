import { useEffect, useState } from 'react';
import { Card, Spin } from 'antd';
import Plot from './plotly';
import { getLiveHistory, type LiveHistoryPoint } from '../api/client';
import { useIsMobile } from '../hooks/useResponsive';

/** 实盘净值曲线 + 回撤（读快照库；无快照时不渲染）。 */
export default function LiveEquityChart() {
  const isMobile = useIsMobile();
  const [data, setData] = useState<LiveHistoryPoint[] | null>(null);

  useEffect(() => {
    getLiveHistory(180).then(setData).catch(() => setData([]));
  }, []);

  if (data === null) return <Spin size="small" style={{ marginBottom: 16 }} />;
  if (data.length === 0) return null;

  const x = data.map((d) => d.ts);
  return (
    <Card size="small" title="实盘净值 & 回撤" style={{ marginBottom: 16 }}>
      <Plot
        data={[
          {
            x, y: data.map((d) => d.net_liquidation),
            type: 'scatter', mode: 'lines', name: '净值',
            line: { color: '#1677ff', width: 1.5 }, yaxis: 'y',
          },
          {
            x, y: data.map((d) => d.drawdown_pct),
            type: 'scatter', mode: 'lines', name: '回撤%',
            fill: 'tozeroy', line: { color: '#cf1322', width: 1 },
            fillcolor: 'rgba(207,19,34,0.12)', yaxis: 'y2',
          },
        ]}
        layout={{
          height: isMobile ? 260 : 340,
          margin: { l: 60, r: 55, t: 10, b: 40 },
          yaxis: { title: { text: '净值' } },
          yaxis2: { title: { text: '回撤%' }, overlaying: 'y', side: 'right', ticksuffix: '%' },
          legend: { orientation: 'h', y: -0.2 },
          hovermode: 'x unified',
        }}
        config={{ responsive: true, displayModeBar: false }}
        useResizeHandler
        style={{ width: '100%' }}
      />
    </Card>
  );
}
