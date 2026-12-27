import { useEffect, useRef, useState } from 'react';
import ActivateModal from './ActivateModal';
import { Card, Button, Tag, Table, Alert, Statistic, Row, Col, Tooltip } from 'antd';
import { SafetyCertificateOutlined, PlayCircleOutlined } from '@ant-design/icons';
import { runWalkforward, getWalkforward, type WalkforwardJob, type WalkforwardSplit } from '../api/client';

interface Props {
  strategyId: string;
  ticker: string;
}

const VERDICT_COLOR: Record<string, string> = { PASS: 'green', WARN: 'orange', FAIL: 'red' };
const VERDICT_TEXT: Record<string, string> = {
  PASS: '稳健，且跑赢买入持有',
  WARN: '谨慎，未达到自动下单标准',
  FAIL: '不通过',
};

const pct = (v?: number | null) => (v == null ? '-' : `${v.toFixed(1)}%`);

/** 稳健性验证（walk-forward）：对所选策略+标的发起 WF，轮询并展示判定与逐 split。 */
export default function WalkforwardPanel({ strategyId, ticker }: Props) {
  const [job, setJob] = useState<WalkforwardJob | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [activateOpen, setActivateOpen] = useState(false);
  const timer = useRef<ReturnType<typeof setInterval> | null>(null);

  useEffect(() => () => { if (timer.current) clearInterval(timer.current); }, []);

  const poll = (id: number) => {
    if (timer.current) clearInterval(timer.current);
    timer.current = setInterval(async () => {
      try {
        const j = await getWalkforward(id);
        setJob(j);
        if (j.status !== 'running') {
          if (timer.current) clearInterval(timer.current);
          setLoading(false);
          if (j.status === 'failed') setError(j.error || '验证失败');
        }
      } catch {
        if (timer.current) clearInterval(timer.current);
        setLoading(false);
      }
    }, 3000);
  };

  const run = async () => {
    setLoading(true);
    setError('');
    setJob(null);
    try {
      const { id } = await runWalkforward(strategyId, ticker);
      poll(id);
    } catch (e) {
      setLoading(false);
      setError((e as Error).message || '发起失败');
    }
  };

  const s = job?.summary;

  return (
    <Card
      size="small"
      title={<span><SafetyCertificateOutlined /> 稳健性验证（walk-forward）</span>}
      style={{ marginBottom: 16 }}
      extra={
        <Button type="primary" size="small" loading={loading}
          disabled={!strategyId || !ticker} onClick={run}>
          运行验证
        </Button>
      }
    >
      <div style={{ color: '#888', fontSize: 12, marginBottom: 8 }}>
        逐年 anchored walk-forward：只用历史样本选参，到未见过的样本外验证，再和同期买入持有比较。
        {ticker ? ` 当前：${strategyId} / ${ticker}` : ' 请先在上方选择标的'}
      </div>

      {error && <Alert type="error" message={error} showIcon style={{ marginBottom: 8 }} />}

      {loading && !job?.summary && (
        <Alert type="info" showIcon message="验证运行中…（IS 网格选参 × 多个 OOS 窗口，可能需 1-2 分钟）" />
      )}

      {job?.status === 'completed' && s && (
        <>
          <div style={{ marginBottom: 12 }}>
            <Tag color={VERDICT_COLOR[job.verdict || 'FAIL']} style={{ fontSize: 14, padding: '2px 10px' }}>
              {job.verdict} · {VERDICT_TEXT[job.verdict || 'FAIL']}
            </Tag>
            {s.low_confidence && (
              <Tooltip title="OOS 窗口 < 4，样本不足，判定置信度低">
                <Tag color="default">样本不足</Tag>
              </Tooltip>
            )}
            <Button
              type="primary" size="small" style={{ marginLeft: 12 }}
              icon={<PlayCircleOutlined />}
              onClick={() => setActivateOpen(true)}
            >
              启用到实盘
            </Button>
          </div>
          {!!s.reasons?.length && (
            <Alert
              type={job.verdict === 'WARN' ? 'warning' : 'error'} style={{ marginBottom: 12 }}
              message={s.reasons.map((r) => <div key={r}>{r}</div>)}
            />
          )}
          <Row gutter={[16, 8]} style={{ marginBottom: 12 }}>
            <Col xs={12} sm={4}><Statistic title="OOS 年化" value={pct(s.oos_cagr)} /></Col>
            <Col xs={12} sm={4}>
              <Tooltip title={`${s.oos_windows} 个样本外年份里，跑赢买入持有的占 ${((s.beat_ratio ?? 0) * 100).toFixed(0)}%`}>
                <Statistic title="同期买入持有" value={pct(s.hold_cagr)} />
              </Tooltip>
            </Col>
            <Col xs={12} sm={4}><Statistic title="OOS 窗口" value={s.oos_windows} /></Col>
            <Col xs={12} sm={4}><Statistic title="OOS 中位夏普" value={s.oos_sharpe_median ?? '-'} /></Col>
            <Col xs={12} sm={4}>
              <Statistic title="正收益占比" value={`${(s.positive_ratio * 100).toFixed(0)}%`} />
            </Col>
            <Col xs={12} sm={4}>
              <Tooltip title="IS 选中夏普均值 − OOS 实际夏普均值，越大越过拟合">
                <Statistic title="IS-OOS 落差" value={s.is_oos_gap ?? '-'} />
              </Tooltip>
            </Col>
          </Row>
          <Table<WalkforwardSplit>
            dataSource={job.splits || []}
            rowKey="oos_year"
            size="small"
            pagination={false}
            scroll={{ x: 'max-content' }}
            columns={[
              { title: 'OOS 年', dataIndex: 'oos_year' },
              { title: '选中参数', dataIndex: 'params',
                render: (p: Record<string, number>) => Object.entries(p).map(([k, v]) => `${k}=${v}`).join(' ') },
              { title: 'IS 夏普', dataIndex: 'is_sharpe', render: (v: number | null) => v?.toFixed(2) ?? '-' },
              { title: 'OOS 夏普', dataIndex: 'oos_sharpe',
                render: (v: number | null) => <span style={{ color: (v ?? 0) >= 0 ? '#3f8600' : '#cf1322' }}>{v?.toFixed(2) ?? '-'}</span> },
              { title: 'OOS 收益', dataIndex: 'oos_return',
                render: (v: number) => <span style={{ color: v >= 0 ? '#3f8600' : '#cf1322' }}>{v.toFixed(1)}%</span> },
              { title: '同期买入持有', dataIndex: 'hold_return', render: (v?: number) => pct(v) },
              { title: 'OOS 回撤', dataIndex: 'oos_dd', render: (v: number) => `${v.toFixed(1)}%` },
            ]}
          />
        </>
      )}
      <ActivateModal
        open={activateOpen}
        onClose={() => setActivateOpen(false)}
        strategyId={strategyId}
        ticker={ticker}
        params={(job?.summary as unknown as { best_params?: Record<string, unknown> })?.best_params || {}}
        wfJobId={job?.id ?? null}
        wfVerdict={job?.verdict ?? null}
      />
    </Card>
  );
}
