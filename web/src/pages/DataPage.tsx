import { useEffect, useState } from 'react';
import { Select, Alert, Spin, Card } from 'antd';
import Plot from '../components/plotly';
import { getTickers, getPrices } from '../api/client';
import type { PriceRecord } from '../api/client';
import { useIsMobile } from '../hooks/useResponsive';
import DataHealthPanel from '../components/DataHealthPanel';
import DateRangePicker from '../components/DateRangePicker';
import { DATA_DEFAULT_RANGE, DATA_RANGE_PRESETS } from '../components/dateRanges';
import type { DateRange } from '../components/dateRanges';

const INTERVAL_OPTIONS = [
  { label: '日线 1d', value: '1d' },
  { label: '小时 1h', value: '1h' },
  { label: '30 分钟', value: '30m' },
  { label: '15 分钟', value: '15m' },
  { label: '5 分钟', value: '5m' },
  { label: '1 分钟', value: '1m' },
];

export default function DataPage() {
  const isMobile = useIsMobile();
  const [tickers, setTickers] = useState<string[]>([]);
  const [ticker, setTicker] = useState<string>('');
  const [interval, setInterval] = useState<string>('1d');
  const [dates, setDates] = useState<DateRange>(DATA_DEFAULT_RANGE());
  const [prices, setPrices] = useState<PriceRecord[]>([]);
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    getTickers().then((list) => {
      setTickers(list);
      if (list.length > 0) {
        const def = list.includes('USO') ? 'USO' : list[0];
        setTicker(def);
      }
    });
  }, []);

  useEffect(() => {
    if (!ticker) return;
    setLoading(true);
    getPrices(ticker, dates[0].format('YYYY-MM-DD'), dates[1].format('YYYY-MM-DD'), interval)
      .then(setPrices)
      .finally(() => setLoading(false));
  }, [ticker, dates, interval]);

  if (tickers.length === 0) {
    return <Alert title="数据库为空" description="请先运行 python crawler/core/scheduler.py --once 下载数据" type="warning" showIcon />;
  }

  return (
    <div>
      <DataHealthPanel />
      <div style={{ display: 'flex', gap: 16, marginBottom: 24, alignItems: 'center', flexWrap: 'wrap' }}>
        <Select
          value={ticker}
          onChange={setTicker}
          style={{ width: 160 }}
          options={tickers.map((t) => ({ label: t, value: t }))}
        />
        <Select
          value={interval}
          onChange={setInterval}
          style={{ width: 140 }}
          options={INTERVAL_OPTIONS}
        />
        <DateRangePicker value={dates} onChange={setDates} presets={DATA_RANGE_PRESETS} />
        <span style={{ color: '#888' }}>{prices.length} bars</span>
      </div>

      <Spin spinning={loading}>
        {prices.length > 0 ? (
          <Card>
            <Plot
              data={[
                {
                  type: 'candlestick',
                  x: prices.map((p) => p.datetime),
                  open: prices.map((p) => p.open),
                  high: prices.map((p) => p.high),
                  low: prices.map((p) => p.low),
                  close: prices.map((p) => p.close),
                  increasing: { line: { color: '#cf1322' } },
                  decreasing: { line: { color: '#3f8600' } },
                  name: 'K线',
                },
              ]}
              layout={{
                title: { text: `${ticker} ${interval} K线` },
                xaxis: { rangeslider: { visible: false }, type: interval === '1d' ? 'date' : 'category' },
                height: isMobile ? 360 : 500,
                margin: isMobile ? { t: 40, b: 40, l: 40, r: 10 } : undefined,
              }}
              config={{ responsive: true }}
              useResizeHandler
              style={{ width: '100%' }}
            />
            <Plot
              data={[
                {
                  type: 'bar',
                  x: prices.map((p) => p.datetime),
                  y: prices.map((p) => p.volume),
                  marker: { color: 'rgba(100,149,237,0.5)' },
                  name: '成交量',
                },
              ]}
              layout={{ height: isMobile ? 140 : 200, margin: { t: 10 } }}
              config={{ responsive: true }}
              useResizeHandler
              style={{ width: '100%' }}
            />
          </Card>
        ) : (
          !loading && <Alert title="该日期范围内无数据" type="info" showIcon />
        )}
      </Spin>
    </div>
  );
}
