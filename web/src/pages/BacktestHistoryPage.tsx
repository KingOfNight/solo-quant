import { useEffect, useState } from 'react';
import { Table, Select, Button, Card, Collapse, Alert, Spin, Tag, Descriptions, Popconfirm, message } from 'antd';
import { getBacktestHistory, getBacktestDetail, getBacktestCompare, getBacktestEquity, getStrategies, deleteBacktest, deleteBatchBacktests } from '../api/client';
import type { BacktestJob, BacktestCompareItem, StrategyMeta } from '../api/client';
import EquityChart from '../components/EquityChart';
import type { EquitySeries } from '../components/EquityChart';

export default function BacktestHistoryPage() {
  const [jobs, setJobs] = useState<BacktestJob[]>([]);
  const [strategies, setStrategies] = useState<StrategyMeta[]>([]);
  const [loading, setLoading] = useState(true);
  const [filterStrategy, setFilterStrategy] = useState<string | undefined>();
  const [selectedIds, setSelectedIds] = useState<number[]>([]);
  const [compareData, setCompareData] = useState<BacktestCompareItem[] | null>(null);
  const [expandedId, setExpandedId] = useState<number | null>(null);
  const [expandedDetail, setExpandedDetail] = useState<BacktestJob | null>(null);

  const load = () => {
    setLoading(true);
    Promise.all([
      getBacktestHistory(filterStrategy ? { strategy_id: filterStrategy } : undefined),
      getStrategies(),
    ]).then(([h, s]) => {
      setJobs(h);
      setStrategies(s);
    }).finally(() => setLoading(false));
  };

  useEffect(load, [filterStrategy]);

  const handleExpand = async (id: number) => {
    if (expandedId === id) {
      setExpandedId(null);
      return;
    }
    setExpandedId(id);
    const detail = await getBacktestDetail(id);
    setExpandedDetail(detail);
  };

  const [chartSeries, setChartSeries] = useState<EquitySeries[]>([]);
  const [chartLoading, setChartLoading] = useState(false);
  const [chartWarning, setChartWarning] = useState('');

  const handleCompare = async () => {
    if (selectedIds.length < 2) return;
    const data = await getBacktestCompare(selectedIds);
    setCompareData(data);
  };

  const handleChartCompare = async () => {
    if (selectedIds.length < 2) return;
    setChartLoading(true);
    setChartWarning('');
    const series: EquitySeries[] = [];
    const noData: number[] = [];

    for (const id of selectedIds) {
      const equity = await getBacktestEquity(id);
      const job = jobs.find((j) => j.id === id);
      const label = job ? `${job.strategy_id} / ${job.ticker}${job.config_name ? ` / ${job.config_name}` : ''}` : `#${id}`;
      if (equity.length > 0) {
        series.push({ label, data: equity });
      } else {
        noData.push(id);
      }
    }

    if (noData.length > 0) {
      setChartWarning(`以下记录无净值数据: ${noData.map((id) => `#${id}`).join(', ')}`);
    }
    setChartSeries(series);
    setChartLoading(false);
  };

  const handleDelete = async (id: number) => {
    await deleteBacktest(id);
    message.success('已删除');
    setSelectedIds((prev) => prev.filter((i) => i !== id));
    load();
  };

  const columns = [
    { title: '策略', dataIndex: 'strategy_id', key: 'strategy_id' },
    { title: '版本', dataIndex: 'strategy_version', key: 'sv', render: (v: number) => `v${v}` },
    { title: '配置', dataIndex: 'config_name', key: 'config', render: (v: string) => v || '临时参数' },
    { title: '标的', dataIndex: 'ticker', key: 'ticker' },
    {
      title: '总收益率', key: 'return',
      render: (_: unknown, r: BacktestJob) => r.metrics['总收益率'] || '-',
    },
    {
      title: '夏普比率', key: 'sharpe',
      render: (_: unknown, r: BacktestJob) => r.metrics['年化夏普比率'] || '-',
    },
    {
      title: '最大回撤', key: 'drawdown',
      render: (_: unknown, r: BacktestJob) => r.metrics['最大回撤'] || '-',
    },
    {
      title: '状态', dataIndex: 'status', key: 'status',
      render: (s: string) => (
        <Tag color={s === 'completed' ? 'green' : s === 'failed' ? 'red' : 'blue'}>{s}</Tag>
      ),
    },
    { title: '时间', dataIndex: 'created_at', key: 'created_at', width: 160 },
    {
      title: '操作', key: 'action',
      render: (_: unknown, r: BacktestJob) => (
        <>
          <Button size="small" type="link" onClick={() => handleExpand(r.id)}>
            {expandedId === r.id ? '收起' : '详情'}
          </Button>
          <Popconfirm title="确定删除此回测记录？" onConfirm={() => handleDelete(r.id)} okText="删除" cancelText="取消">
            <Button size="small" type="link" danger>删除</Button>
          </Popconfirm>
        </>
      ),
    },
  ];

  return (
    <div>
      <div style={{ display: 'flex', gap: 16, marginBottom: 16, alignItems: 'center', flexWrap: 'wrap' }}>
        <Select
          value={filterStrategy}
          onChange={setFilterStrategy}
          allowClear
          placeholder="按策略筛选"
          style={{ width: 200 }}
          options={strategies.map((s) => ({ label: s.label, value: s.id }))}
        />
        <Button
          onClick={handleCompare}
          disabled={selectedIds.length < 2}
        >
          对比选中 ({selectedIds.length})
        </Button>
        <Button
          onClick={handleChartCompare}
          disabled={selectedIds.length < 2}
          loading={chartLoading}
        >
          图表对比
        </Button>
        <Popconfirm
          title={`确定删除选中的 ${selectedIds.length} 条记录？`}
          onConfirm={async () => {
            await deleteBatchBacktests(selectedIds);
            message.success(`已删除 ${selectedIds.length} 条记录`);
            setSelectedIds([]);
            load();
          }}
          okText="删除"
          cancelText="取消"
          disabled={selectedIds.length === 0}
        >
          <Button danger disabled={selectedIds.length === 0}>
            删除选中 ({selectedIds.length})
          </Button>
        </Popconfirm>
      </div>

      <Spin spinning={loading}>
        <Table
          dataSource={jobs}
          columns={columns}
          rowKey="id"
          size="small"
          pagination={{ pageSize: 20 }}
          scroll={{ x: 'max-content' }}
          rowSelection={{
            selectedRowKeys: selectedIds,
            onChange: (keys) => setSelectedIds(keys as number[]),
          }}
          expandable={{
            expandedRowKeys: expandedId ? [expandedId] : [],
            expandedRowRender: () => expandedDetail ? (
              <div style={{ padding: 8 }}>
                <Descriptions size="small" bordered column={{ xs: 1, sm: 2 }}>
                  <Descriptions.Item label="区间">{expandedDetail.fromdate} ~ {expandedDetail.todate}</Descriptions.Item>
                  <Descriptions.Item label="初始资金">${expandedDetail.cash.toLocaleString()}</Descriptions.Item>
                  <Descriptions.Item label="手续费">{expandedDetail.commission * 100}%</Descriptions.Item>
                  <Descriptions.Item label="参数">
                    <pre style={{ margin: 0, fontSize: 12 }}>{JSON.stringify(expandedDetail.params_snapshot, null, 2)}</pre>
                  </Descriptions.Item>
                </Descriptions>
                {expandedDetail.raw_output && (
                  <Collapse
                    items={[{
                      key: '1',
                      label: '完整输出',
                      children: <pre style={{ whiteSpace: 'pre-wrap', fontSize: 11 }}>{expandedDetail.raw_output}</pre>,
                    }]}
                    style={{ marginTop: 8 }}
                  />
                )}
              </div>
            ) : <Spin size="small" />,
            showExpandColumn: false,
          }}
        />
      </Spin>

      {compareData && (
        <Card title="回测对比" style={{ marginTop: 16 }} extra={<Button size="small" onClick={() => setCompareData(null)}>关闭</Button>}>
          <Table
            dataSource={compareData}
            columns={[
              { title: 'ID', dataIndex: 'id', key: 'id' },
              { title: '策略', dataIndex: 'strategy_id', key: 'sid' },
              { title: '版本', dataIndex: 'strategy_version', key: 'sv', render: (v: number) => `v${v}` },
              { title: '配置', dataIndex: 'config_name', key: 'cn', render: (v: string) => v || '临时' },
              { title: '标的', dataIndex: 'ticker', key: 'ticker' },
              { title: '总收益率', key: 'ret', render: (_: unknown, r: BacktestCompareItem) => r.metrics['总收益率'] || '-' },
              { title: '夏普比率', key: 'sharpe', render: (_: unknown, r: BacktestCompareItem) => r.metrics['年化夏普比率'] || '-' },
              { title: '最大回撤', key: 'dd', render: (_: unknown, r: BacktestCompareItem) => r.metrics['最大回撤'] || '-' },
              {
                title: '参数', key: 'params',
                render: (_: unknown, r: BacktestCompareItem) => (
                  <pre style={{ margin: 0, fontSize: 11 }}>{JSON.stringify(r.params_snapshot)}</pre>
                ),
              },
            ]}
            rowKey="id"
            size="small"
            pagination={false}
            scroll={{ x: 'max-content' }}
          />
        </Card>
      )}

      {chartWarning && <Alert title="提示" description={chartWarning} type="warning" showIcon style={{ marginTop: 16 }} />}

      {chartSeries.length > 0 && (
        <Card title="收益曲线对比" style={{ marginTop: 16 }} extra={<Button size="small" onClick={() => setChartSeries([])}>关闭</Button>}>
          <EquityChart series={chartSeries} />
        </Card>
      )}
    </div>
  );
}
