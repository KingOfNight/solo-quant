import { useState, useEffect, useCallback, useRef, useMemo } from 'react';
import {
  Card, Table, Alert, Statistic, Switch, Select, Button, Spin, Row, Col,
  Tabs, Tag, Drawer, Empty,
} from 'antd';
import { ReloadOutlined, LineChartOutlined } from '@ant-design/icons';
import type { ColumnsType } from 'antd/es/table';
import Plot from '../components/plotly';
import { upDownColor } from '../utils/colors';
import { useIsMobile } from '../hooks/useResponsive';
import LiveEquityChart from '../components/LiveEquityChart';
import {
  getPortfolioSnapshot,
  getOpenOrders,
  getExecutions,
  getIBBars,
  type PortfolioSnapshot,
  type PortfolioPosition,
  type OpenOrder,
  type Execution,
  type IBBar,
} from '../api/client';

const INTERVAL_OPTIONS = [
  { label: '10s', value: 10_000 },
  { label: '30s', value: 30_000 },
  { label: '60s', value: 60_000 },
];

const BAR_INTERVAL_OPTIONS = [
  { label: '日线', value: '1d' },
  { label: '1 小时', value: '1h' },
  { label: '15 分钟', value: '15m' },
  { label: '5 分钟', value: '5m' },
];

const pnlColor = upDownColor;   // 全站同一涨跌配色，见 utils/colors
const moneyFmt = (v: number) => v.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });

// ── 持仓表 ──────────────────────────────────────────────

function makePositionColumns(onShowChart: (p: PortfolioPosition) => void): ColumnsType<PortfolioPosition> {
  return [
    { title: '标的', dataIndex: 'symbol', key: 'symbol', sorter: (a, b) => a.symbol.localeCompare(b.symbol) },
    { title: '数量', dataIndex: 'qty', key: 'qty', align: 'right', sorter: (a, b) => a.qty - b.qty },
    { title: '成本价', dataIndex: 'avg_cost', key: 'avg_cost', align: 'right', render: moneyFmt, sorter: (a, b) => a.avg_cost - b.avg_cost },
    { title: '市价', dataIndex: 'market_price', key: 'market_price', align: 'right', render: moneyFmt, sorter: (a, b) => a.market_price - b.market_price },
    { title: '市值', dataIndex: 'market_value', key: 'market_value', align: 'right', render: moneyFmt, sorter: (a, b) => a.market_value - b.market_value },
    {
      title: '未实现盈亏', dataIndex: 'unrealized_pnl', key: 'unrealized_pnl', align: 'right',
      render: (v: number) => <span style={{ color: pnlColor(v) }}>{moneyFmt(v)}</span>,
      sorter: (a, b) => a.unrealized_pnl - b.unrealized_pnl,
    },
    {
      title: '盈亏%', dataIndex: 'pnl_pct', key: 'pnl_pct', align: 'right',
      render: (v: number) => <span style={{ color: pnlColor(v) }}>{v.toFixed(2)}%</span>,
      sorter: (a, b) => a.pnl_pct - b.pnl_pct,
    },
    {
      title: '权重%', dataIndex: 'weight_pct', key: 'weight_pct', align: 'right',
      render: (v: number) => `${v.toFixed(2)}%`,
      sorter: (a, b) => a.weight_pct - b.weight_pct,
    },
    {
      title: 'K 线', key: 'action', align: 'center',
      render: (_, p) => (
        <Button type="link" size="small" icon={<LineChartOutlined />} onClick={() => onShowChart(p)}>
          查看
        </Button>
      ),
    },
  ];
}

// ── 持仓卡片（移动端）────────────────────────────────────

function PositionCards({
  positions, onShowChart,
}: {
  positions: PortfolioPosition[];
  onShowChart: (p: PortfolioPosition) => void;
}) {
  if (positions.length === 0) {
    return <Empty description="暂无持仓" image={Empty.PRESENTED_IMAGE_SIMPLE} />;
  }
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
      {positions.map((p) => (
        <Card key={p.conid} size="small">
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8 }}>
            <span style={{ fontWeight: 600, fontSize: 15 }}>{p.symbol}</span>
            <span style={{ color: pnlColor(p.unrealized_pnl), fontWeight: 600 }}>
              {moneyFmt(p.unrealized_pnl)} ({p.pnl_pct.toFixed(2)}%)
            </span>
          </div>
          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 4, fontSize: 13, color: '#595959' }}>
            <span>数量 {p.qty}</span>
            <span style={{ textAlign: 'right' }}>权重 {p.weight_pct.toFixed(2)}%</span>
            <span>成本 {moneyFmt(p.avg_cost)}</span>
            <span style={{ textAlign: 'right' }}>市价 {moneyFmt(p.market_price)}</span>
            <span>市值 {moneyFmt(p.market_value)}</span>
            <span style={{ textAlign: 'right' }}>
              <Button type="link" size="small" icon={<LineChartOutlined />} onClick={() => onShowChart(p)} style={{ padding: 0, height: 'auto' }}>
                K 线
              </Button>
            </span>
          </div>
        </Card>
      ))}
    </div>
  );
}

// ── 挂单表 ──────────────────────────────────────────────

const orderColumns: ColumnsType<OpenOrder> = [
  { title: '订单号', dataIndex: 'orderId', key: 'orderId' },
  { title: '标的', dataIndex: 'symbol', key: 'symbol' },
  {
    title: '方向', dataIndex: 'action', key: 'action',
    render: (v: string) => <Tag color={v === 'BUY' ? 'green' : 'red'}>{v}</Tag>,
  },
  { title: '数量', dataIndex: 'totalQuantity', key: 'totalQuantity', align: 'right' },
  { title: '类型', dataIndex: 'orderType', key: 'orderType' },
  {
    title: '限价', dataIndex: 'lmtPrice', key: 'lmtPrice', align: 'right',
    render: (v: number) => (v > 0 ? moneyFmt(v) : '-'),
  },
  {
    title: '状态', dataIndex: 'status', key: 'status',
    render: (v: string) => <Tag>{v}</Tag>,
  },
];

// ── 成交表 ──────────────────────────────────────────────

const execColumns: ColumnsType<Execution> = [
  {
    title: '时间', dataIndex: 'time', key: 'time',
    render: (v: string) => v.replace(/^(\d{4})(\d{2})(\d{2})/, '$1-$2-$3'),
  },
  { title: '标的', dataIndex: 'symbol', key: 'symbol' },
  {
    title: '方向', dataIndex: 'side', key: 'side',
    render: (v: string) => <Tag color={v === 'BOT' ? 'green' : 'red'}>{v === 'BOT' ? '买入' : '卖出'}</Tag>,
  },
  { title: '数量', dataIndex: 'shares', key: 'shares', align: 'right' },
  { title: '成交价', dataIndex: 'price', key: 'price', align: 'right', render: moneyFmt },
  { title: '累计数量', dataIndex: 'cumQty', key: 'cumQty', align: 'right' },
  { title: '均价', dataIndex: 'avgPrice', key: 'avgPrice', align: 'right', render: moneyFmt },
];

// ── K 线图 Drawer ──────────────────────────────────────

function ChartDrawer({
  open, onClose, position, orders, executions,
}: {
  open: boolean;
  onClose: () => void;
  position: PortfolioPosition | null;
  orders: OpenOrder[];
  executions: Execution[];
}) {
  const isMobile = useIsMobile();
  const [bars, setBars] = useState<IBBar[]>([]);
  const [interval, setInterval_] = useState('1d');
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    if (!open || !position) return;
    setLoading(true);
    getIBBars(position.symbol, interval, interval === '1d' ? '1 Y' : '1 M')
      .then(setBars)
      .catch(() => setBars([]))
      .finally(() => setLoading(false));
  }, [open, position, interval]);

  const symbolExecs = useMemo(
    () => executions.filter(e => position && e.symbol === position.symbol),
    [executions, position],
  );
  const symbolOrders = useMemo(
    () => orders.filter(o => position && o.symbol === position.symbol),
    [orders, position],
  );

  const plotData: Plotly.Data[] = [];
  if (bars.length > 0) {
    plotData.push({
      type: 'candlestick',
      x: bars.map(b => b.date),
      open: bars.map(b => b.open),
      high: bars.map(b => b.high),
      low: bars.map(b => b.low),
      close: bars.map(b => b.close),
      name: 'K 线',
      increasing: { line: { color: '#3f8600' } },
      decreasing: { line: { color: '#cf1322' } },
    } as Plotly.Data);
  }

  // 成交点标记
  if (symbolExecs.length > 0) {
    const buys = symbolExecs.filter(e => e.side === 'BOT');
    const sells = symbolExecs.filter(e => e.side === 'SLD');
    if (buys.length > 0) {
      plotData.push({
        type: 'scatter',
        mode: 'markers',
        name: '买入成交',
        x: buys.map(e => e.time.slice(0, 8).replace(/(\d{4})(\d{2})(\d{2})/, '$1-$2-$3')),
        y: buys.map(e => e.price),
        marker: { symbol: 'triangle-up', size: 12, color: '#3f8600' },
        text: buys.map(e => `买入 ${e.shares} @ ${e.price}`),
        hoverinfo: 'text',
      } as Plotly.Data);
    }
    if (sells.length > 0) {
      plotData.push({
        type: 'scatter',
        mode: 'markers',
        name: '卖出成交',
        x: sells.map(e => e.time.slice(0, 8).replace(/(\d{4})(\d{2})(\d{2})/, '$1-$2-$3')),
        y: sells.map(e => e.price),
        marker: { symbol: 'triangle-down', size: 12, color: '#cf1322' },
        text: sells.map(e => `卖出 ${e.shares} @ ${e.price}`),
        hoverinfo: 'text',
      } as Plotly.Data);
    }
  }

  // 挂单价格横线
  const shapes: Partial<Plotly.Shape>[] = symbolOrders
    .filter(o => o.lmtPrice > 0)
    .map(o => ({
      type: 'line',
      xref: 'paper', x0: 0, x1: 1,
      yref: 'y', y0: o.lmtPrice, y1: o.lmtPrice,
      line: { color: o.action === 'BUY' ? '#3f8600' : '#cf1322', dash: 'dash', width: 1 },
    }));
  const annotations: Partial<Plotly.Annotations>[] = symbolOrders
    .filter(o => o.lmtPrice > 0)
    .map(o => ({
      xref: 'paper', x: 1, xanchor: 'right',
      yref: 'y', y: o.lmtPrice, yanchor: 'bottom',
      text: `${o.action} ${o.totalQuantity} @ ${o.lmtPrice}`,
      showarrow: false,
      bgcolor: o.action === 'BUY' ? '#f6ffed' : '#fff1f0',
      bordercolor: o.action === 'BUY' ? '#3f8600' : '#cf1322',
      borderwidth: 1,
      font: { size: 10 },
    }));

  return (
    <Drawer
      title={position ? `${position.symbol} K 线` : ''}
      placement="right"
      width={isMobile ? '100%' : 900}
      open={open}
      onClose={onClose}
    >
      <div style={{ marginBottom: 12 }}>
        <Select
          value={interval}
          onChange={setInterval_}
          options={BAR_INTERVAL_OPTIONS}
          style={{ width: 120 }}
          size="small"
        />
        <span style={{ marginLeft: 16, color: '#888' }}>
          成交: {symbolExecs.length} · 挂单: {symbolOrders.length}
        </span>
      </div>
      <Spin spinning={loading}>
        {bars.length > 0 ? (
          <Plot
            data={plotData}
            layout={{
              height: isMobile ? 380 : 500,
              margin: { t: 10, b: 40, l: 50, r: 10 },
              xaxis: { rangeslider: { visible: false } },
              shapes,
              annotations,
              showlegend: true,
              legend: { orientation: 'h', y: -0.15 },
            }}
            config={{ displayModeBar: false, responsive: true }}
            useResizeHandler
            style={{ width: '100%' }}
          />
        ) : (
          !loading && <Empty description="暂无 K 线数据" />
        )}
      </Spin>
    </Drawer>
  );
}

// ── LivePage 主体 ──────────────────────────────────────

export default function LivePage() {
  const isMobile = useIsMobile();
  const [snapshot, setSnapshot] = useState<PortfolioSnapshot | null>(null);
  const [orders, setOrders] = useState<OpenOrder[]>([]);
  const [executions, setExecutions] = useState<Execution[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [autoRefresh, setAutoRefresh] = useState(true);
  const [interval, setInterval_] = useState(30_000);
  const timerRef = useRef<ReturnType<typeof setInterval> | null>(null);

  const [chartOpen, setChartOpen] = useState(false);
  const [chartPosition, setChartPosition] = useState<PortfolioPosition | null>(null);

  const fetchAll = useCallback(async () => {
    setLoading(true);
    try {
      const [snap, ords, execs] = await Promise.all([
        getPortfolioSnapshot(),
        getOpenOrders().catch(() => []),
        getExecutions().catch(() => []),
      ]);
      setSnapshot(snap);
      setOrders(ords);
      setExecutions(execs);
      setError('');
    } catch {
      setError('无法连接 IB TWS，请确认 TWS 或 IB Gateway 已启动并完成登录');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { fetchAll(); }, [fetchAll]);

  useEffect(() => {
    if (timerRef.current) clearInterval(timerRef.current);
    if (autoRefresh) {
      timerRef.current = setInterval(fetchAll, interval);
    }
    return () => { if (timerRef.current) clearInterval(timerRef.current); };
  }, [autoRefresh, interval, fetchAll]);

  const acct = snapshot?.account;
  const positions = snapshot?.positions ?? [];
  const totals = snapshot?.totals;
  const hasPositions = positions.length > 0;
  const ccy = acct?.currency || 'USD';

  const onShowChart = useCallback((p: PortfolioPosition) => {
    setChartPosition(p);
    setChartOpen(true);
  }, []);

  return (
    <div>
      <Alert
        message="需要先启动 TWS 或 IB Gateway"
        description="启动 TWS/IB Gateway 并登录，确保 API 连接已启用（默认端口 TWS: 7496/7497, Gateway: 4001/4002）"
        type="info"
        showIcon
        style={{ marginBottom: 16 }}
      />

      {/* 工具栏 */}
      <div style={{ display: 'flex', alignItems: 'center', gap: 16, marginBottom: 16, flexWrap: 'wrap' }}>
        <Button icon={<ReloadOutlined />} onClick={fetchAll} loading={loading}>刷新</Button>
        <span>自动刷新</span>
        <Switch checked={autoRefresh} onChange={setAutoRefresh} size="small" />
        <Select value={interval} onChange={setInterval_} options={INTERVAL_OPTIONS} style={{ width: 80 }} size="small" />
        {acct && <span style={{ color: '#888' }}>账户 {acct.id} · 币种 {ccy}</span>}
      </div>

      {error && <Alert message={error} type="error" showIcon style={{ marginBottom: 16 }} />}

      <Spin spinning={loading && !snapshot}>
        {/* 账户汇总 — 两行 */}
        {acct && totals && (
          <>
            <Row gutter={12} style={{ marginBottom: 12 }}>
              <Col xs={12} md={6}>
                <Card size="small">
                  <Statistic title="净资产" value={acct.net_liquidation} precision={2} prefix={ccy + ' '} />
                </Card>
              </Col>
              <Col xs={12} md={6}>
                <Card size="small">
                  <Statistic title="可用资金" value={acct.available_funds} precision={2} prefix={ccy + ' '} />
                </Card>
              </Col>
              <Col xs={12} md={6}>
                <Card size="small">
                  <Statistic title="购买力" value={acct.buying_power} precision={2} prefix={ccy + ' '} />
                </Card>
              </Col>
              <Col xs={12} md={6}>
                <Card size="small">
                  <Statistic title="现金" value={acct.total_cash} precision={2} prefix={ccy + ' '} />
                </Card>
              </Col>
            </Row>
            <Row gutter={12} style={{ marginBottom: 16 }}>
              <Col xs={12} md={6}>
                <Card size="small">
                  <Statistic title="毛头寸市值" value={acct.gross_position_value} precision={2} prefix={ccy + ' '} />
                </Card>
              </Col>
              <Col xs={12} md={6}>
                <Card size="small">
                  <Statistic title="维持保证金" value={acct.maint_margin} precision={2} prefix={ccy + ' '} />
                </Card>
              </Col>
              <Col xs={12} md={6}>
                <Card size="small">
                  <Statistic
                    title="未实现盈亏（组合）"
                    value={totals.total_unrealized_pnl}
                    precision={2}
                    prefix={ccy + ' '}
                    valueStyle={{ color: pnlColor(totals.total_unrealized_pnl) }}
                  />
                </Card>
              </Col>
              <Col xs={12} md={6}>
                <Card size="small">
                  <Statistic
                    title="超额流动性"
                    value={acct.excess_liquidity}
                    precision={2}
                    prefix={ccy + ' '}
                  />
                </Card>
              </Col>
            </Row>
          </>
        )}

        {/* 实盘净值曲线（有快照时显示） */}
        <LiveEquityChart />

        {/* 持仓 + 饼图 */}
        <Row gutter={[16, 16]} style={{ marginBottom: 16 }}>
          <Col xs={24} md={hasPositions ? 16 : 24}>
            <Card title={`持仓明细（${positions.length}）`} size="small">
              {isMobile ? (
                <PositionCards positions={positions} onShowChart={onShowChart} />
              ) : (
                <Table<PortfolioPosition>
                  columns={makePositionColumns(onShowChart)}
                  dataSource={positions}
                  rowKey="conid"
                  size="small"
                  pagination={false}
                  scroll={{ x: 'max-content' }}
                  locale={{ emptyText: '暂无持仓' }}
                />
              )}
            </Card>
          </Col>
          {hasPositions && (
            <Col xs={24} md={8}>
              <Card title="持仓分布" size="small">
                <Plot
                  data={[{
                    type: 'pie',
                    labels: positions.map(p => p.symbol),
                    values: positions.map(p => p.market_value),
                    textinfo: 'label+percent',
                    hoverinfo: 'label+value+percent',
                  }]}
                  layout={{
                    margin: { t: 10, b: 10, l: 10, r: 10 },
                    showlegend: false,
                    height: 320,
                  }}
                  config={{ displayModeBar: false, responsive: true }}
                  useResizeHandler
                  style={{ width: '100%' }}
                />
              </Card>
            </Col>
          )}
        </Row>

        {/* 挂单 & 成交 Tab */}
        <Card size="small">
          <Tabs
            items={[
              {
                key: 'orders',
                label: `挂单（${orders.length}）`,
                children: (
                  <Table<OpenOrder>
                    columns={orderColumns}
                    dataSource={orders}
                    rowKey="orderId"
                    size="small"
                    pagination={{ pageSize: 10 }}
                    scroll={{ x: 'max-content' }}
                    locale={{ emptyText: '暂无挂单' }}
                  />
                ),
              },
              {
                key: 'executions',
                label: `成交（${executions.length}）`,
                children: (
                  <Table<Execution>
                    columns={execColumns}
                    dataSource={executions}
                    rowKey="execId"
                    size="small"
                    pagination={{ pageSize: 10 }}
                    scroll={{ x: 'max-content' }}
                    locale={{ emptyText: '暂无当前会话成交记录（IB API 仅返回当前会话成交）' }}
                  />
                ),
              },
            ]}
          />
        </Card>
      </Spin>

      <ChartDrawer
        open={chartOpen}
        onClose={() => setChartOpen(false)}
        position={chartPosition}
        orders={orders}
        executions={executions}
      />
    </div>
  );
}
