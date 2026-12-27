import { useCallback, useEffect, useState } from 'react';
import {
  Alert, Button, Card, Col, Empty, Modal, Row, Spin, Switch, Table, Tag, Tooltip,
  Typography, message,
} from 'antd';
import { EditOutlined, ReloadOutlined, SendOutlined } from '@ant-design/icons';
import type { ColumnsType } from 'antd/es/table';
import {
  getActivations, getAutoOrders, getLiveSignals, pushSignalsNow,
  setActivationStatus, setNotifyFlag,
  type Activation, type ActivationRuntime, type AutoOrder, type EffectiveParam,
  type LiveStrategy, type SignalItem,
} from '../api/client';
import { useIsMobile } from '../hooks/useResponsive';
import ActivateModal from '../components/ActivateModal';

const { Text } = Typography;

/** 动作 → 颜色。observe/hold 保持中性，避免把"不动"渲染成看涨看跌。 */
const ACTION_COLOR: Record<string, string> = {
  buy: 'red', sell: 'green', watch: 'default', hold: 'default', rebalance: 'blue',
};

function StrategyCard({ s, onChanged }: { s: LiveStrategy; onChanged: () => void }) {
  const isMobile = useIsMobile();
  const [saving, setSaving] = useState(false);

  const toggle = async (enabled: boolean) => {
    setSaving(true);
    try {
      await setNotifyFlag(s.notify_key, enabled);
      message.success(`${s.name} 推送已${enabled ? '开启' : '关闭'}`);
      onChanged();
    } catch {
      message.error('保存失败，开关未生效');
    } finally {
      setSaving(false);
    }
  };

  const columns: ColumnsType<SignalItem> = [
    {
      title: '标的', dataIndex: 'ticker', key: 'ticker',
      render: (t: string, r) => (
        <span><code>{t}</code> {r.name}</span>
      ),
    },
    {
      title: '收盘', dataIndex: 'price', key: 'price', align: 'right',
      render: (v?: number) => (v == null ? '—' : v.toFixed(2)),
    },
    {
      title: s.headline, dataIndex: 'action_label', key: 'action',
      align: 'center',
      render: (label: string, r) =>
        r.ok ? <Tag color={ACTION_COLOR[r.action ?? ''] ?? 'default'}>{label}</Tag>
             : <Text type="secondary">{r.reason}</Text>,
    },
    ...(isMobile ? [] : [{
      title: '指标', key: 'detail',
      render: (_: unknown, r: SignalItem) => (
        <Text type="secondary" style={{ fontSize: 12 }}>
          {(r.detail ?? []).map((d) => `${d.label} ${d.value}`).join(' · ')}
        </Text>
      ),
    } as ColumnsType<SignalItem>[number]]),
    {
      title: '建议', dataIndex: 'suggestion', key: 'suggestion',
      render: (v?: string | null) => (v ? <Text>{v}</Text> : <Text type="secondary">—</Text>),
    },
  ];

  return (
    <Card
      size="small"
      style={{ marginBottom: 16 }}
      title={
        <span>
          {s.name}{' '}
          <Tooltip title={s.kind === 'position'
            ? '仓位管理：按固定比例持有，不预测涨跌'
            : '择时：给买/卖/观望判断'}>
            <Tag color={s.kind === 'position' ? 'purple' : 'cyan'}>
              {s.kind === 'position' ? '仓位管理' : '择时'}
            </Tag>
          </Tooltip>
          {s.signal_date && (
            <Text type="secondary" style={{ fontSize: 12, fontWeight: 'normal' }}>
              信号日 {s.signal_date}
            </Text>
          )}
        </span>
      }
      extra={
        s.notify_key ? (
          <span>
            <Text type="secondary" style={{ fontSize: 12, marginRight: 8 }}>推送</Text>
            <Switch size="small" checked={s.notify_enabled} loading={saving} onChange={toggle} />
          </span>
        ) : null
      }
    >
      {s.error && <Alert type="error" showIcon message={`计算失败：${s.error}`} />}
      {!s.error && s.stale && (
        <Alert
          type="warning" showIcon style={{ marginBottom: 12 }}
          message={`数据过期：信号基于 ${s.signal_date}，不是最近交易日。请确认采集调度器在运行。`}
        />
      )}
      {s.note && (
        <div style={{ marginBottom: 8 }}><Text type="secondary" style={{ fontSize: 12 }}>{s.note}</Text></div>
      )}
      {!s.error && (
        <Table
          size="small" rowKey="ticker" pagination={false}
          columns={columns} dataSource={s.items}
          locale={{ emptyText: <Empty description="无标的" /> }}
        />
      )}
    </Card>
  );
}

const ORDER_COLOR: Record<string, string> = { placed: 'blue', rejected: 'orange', error: 'red' };

const fmt = (v: unknown) =>
  typeof v === 'number' ? String(v) : typeof v === 'boolean' ? (v ? '是' : '否') : String(v);

/** 实际生效的参数表。展开行里显示，默认值与改动值一并列出以便对照。 */
function EffectiveParams({ rt }: { rt?: ActivationRuntime }) {
  if (!rt) return <Text type="secondary">—</Text>;
  if (rt.error) return <Alert type="error" showIcon message={rt.error} />;
  if (rt.params_effective.length === 0) {
    return <Text type="secondary">该策略没有可调参数</Text>;
  }
  return (
    <Table
      size="small" rowKey="arg" pagination={false} dataSource={rt.params_effective}
      columns={[
        { title: '参数', dataIndex: 'label', key: 'l',
          render: (l: string, p: EffectiveParam) => (
            <span>{l} <Text type="secondary" style={{ fontSize: 12 }}><code>{p.arg}</code></Text></span>
          ) },
        { title: '生效值', dataIndex: 'value', key: 'v', align: 'right',
          render: (v: unknown, p: EffectiveParam) =>
            p.unknown
              ? <Tooltip title="策略不认识这个参数，执行时会直接报错">
                  <Tag color="red">{fmt(v)} ⚠️</Tag>
                </Tooltip>
              : <Text strong={p.overridden}>{fmt(v)}</Text> },
        { title: '默认值', dataIndex: 'default', key: 'd', align: 'right',
          render: (d: unknown, p: EffectiveParam) =>
            <Text type="secondary">{p.unknown ? '—' : fmt(d)}</Text> },
        { title: '', key: 'f', width: 70,
          render: (_: unknown, p: EffectiveParam) =>
            p.unknown ? <Tag color="red">未知</Tag>
              : p.overridden ? <Tag color="blue">已改</Tag>
                : <Text type="secondary" style={{ fontSize: 12 }}>默认</Text> },
      ]}
    />
  );
}

/** 已启用策略：手动=只提醒，自动=经 IB 下单。与上方"信号脚本"是两套东西。 */
function ActivationsCard({ items, orders, onChanged, onEdit }: {
  items: Activation[]; orders: AutoOrder[]; onChanged: () => void;
  onEdit: (a: Activation) => void;
}) {
  const [busy, setBusy] = useState<string>('');

  const toggle = async (a: Activation, active: boolean) => {
    const key = `${a.strategy_id}@${a.ticker}`;
    setBusy(key);
    try {
      await setActivationStatus(a.strategy_id, a.ticker, active ? 'active' : 'paused');
      message.success(`${key} 已${active ? '恢复' : '暂停'}`);
      onChanged();
    } catch {
      message.error('操作失败');
    } finally {
      setBusy('');
    }
  };

  const cols: ColumnsType<Activation> = [
    {
      title: '策略 / 标的', key: 'k',
      render: (_, a) => (
        <span>
          {a.strategy_id}
          {a.runtime?.strategy_version_running != null && (
            <Tooltip title="加载器实际会加载的版本。策略脚本更新后这里会跟着变。">
              <Text type="secondary" style={{ fontSize: 12 }}>
                {' '}v{a.runtime.strategy_version_running}
              </Text>
            </Tooltip>
          )}
          <br /><code>{a.ticker}</code>
        </span>
      ),
    },
    {
      title: '执行方式', dataIndex: 'mode', key: 'mode', align: 'center',
      render: (m: string, a) => (
        <span>
          <Tag color={m === 'auto' ? 'red' : 'default'}>
            {m === 'auto' ? `自动 · ${a.ib_account}` : '手动提醒'}
          </Tag>
          {!a.ib_tradable && <Tooltip title="A 股无法经 IB 下单"><Tag>仅手动</Tag></Tooltip>}
        </span>
      ),
    },
    {
      title: '生效参数', key: 'params', align: 'center',
      render: (_, a) => {
        const ps = a.runtime?.params_effective ?? [];
        if (a.runtime?.error) return <Tag color="red">跑不起来</Tag>;
        if (!ps.length) return <Text type="secondary">—</Text>;
        const changed = ps.filter((p) => p.overridden).length;
        const bad = ps.filter((p) => p.unknown).length;
        return (
          <span>
            <Text type="secondary" style={{ fontSize: 12 }}>
              {changed ? `${changed} 项已改 / ` : ''}共 {ps.length} 项
            </Text>
            {bad > 0 && <><br /><Tag color="red">{bad} 个未知参数</Tag></>}
          </span>
        );
      },
    },
    {
      title: '重放资金 / 起点', key: 'capital',
      render: (_, a) => {
        const rt = a.runtime;
        if (!rt) return <Text type="secondary">—</Text>;
        return (
          <Text type="secondary" style={{ fontSize: 12 }}>
            <Tooltip title={rt.capital_note}>
              <Text strong type={rt.capital_is_fallback ? 'warning' : undefined}>
                {rt.capital?.toLocaleString(undefined, { maximumFractionDigits: 0 }) ?? '—'}
              </Text>
            </Tooltip>
            {rt.capital_is_fallback && <Tag color="orange" style={{ marginLeft: 4 }}>虚构</Tag>}
            <br />自 {a.replay_start || '全部历史'}
            {rt.data?.bars ? ` · ${rt.data.bars} 根` : ''}
          </Text>
        );
      },
    },
    {
      title: 'WF 判定', dataIndex: 'wf_verdict', key: 'wf', align: 'center',
      render: (v: string | null) =>
        v ? <Tag color={v === 'PASS' ? 'green' : v === 'WARN' ? 'orange' : 'red'}>{v}</Tag>
          : <Text type="secondary">未跑</Text>,
    },
    {
      title: '风控', key: 'risk',
      render: (_, a) => a.mode === 'auto' ? (
        <Text type="secondary" style={{ fontSize: 12 }}>
          单笔≤{a.max_order_value?.toLocaleString()} · {a.max_orders_per_day}笔/日
          <br />白名单 {a.whitelist || a.ticker} · 仅限价单
        </Text>
      ) : <Text type="secondary">—</Text>,
    },
    {
      title: '启用', dataIndex: 'status', key: 'status', align: 'center',
      render: (st: string, a) => (
        <Switch size="small" checked={st === 'active'}
          loading={busy === `${a.strategy_id}@${a.ticker}`}
          onChange={(v) => toggle(a, v)} />
      ),
    },
    {
      title: '', key: 'edit', align: 'center',
      render: (_, a) => (
        <Tooltip title={a.status === 'active'
          ? '运行中不能改。先暂停——资金、起点、参数任何一项变动都可能让信号反向，'
            + '运行中静默换配置等于你以为在跑 A、实际在跑 B。'
          : '修改参数与资金，保存后仍保持暂停'}>
          {/* 禁用的按钮不触发 Tooltip，套一层 span 才能让提示出得来 */}
          <span>
            <Button size="small" icon={<EditOutlined />}
              disabled={a.status === 'active'} onClick={() => onEdit(a)}>
              编辑
            </Button>
          </span>
        </Tooltip>
      ),
    },
  ];

  const orderCols: ColumnsType<AutoOrder> = [
    { title: '时间', dataIndex: 'created_at', key: 't', width: 150 },
    { title: '标的', dataIndex: 'ticker', key: 'tk' },
    { title: '方向', dataIndex: 'action', key: 'a',
      // ERROR 是「策略没跑起来」的占位，不是买卖方向——绝不能渲染成绿色卖出
      render: (v: string) => (
        <Tag color={v === 'BUY' ? 'red' : v === 'SELL' ? 'green' : 'default'}>{v}</Tag>
      ) },
    { title: '数量', dataIndex: 'qty', key: 'q', align: 'right' },
    { title: '限价', dataIndex: 'limit_price', key: 'p', align: 'right',
      render: (v: number | null) => (v == null ? '—' : v.toFixed(2)) },
    { title: '结果', dataIndex: 'status', key: 's', align: 'center',
      render: (v: string) => <Tag color={ORDER_COLOR[v] ?? 'default'}>{v}</Tag> },
    { title: '说明', dataIndex: 'reason', key: 'r', ellipsis: true },
  ];

  return (
    <Card size="small" style={{ marginBottom: 16 }}
      title={<span>已启用策略 <Tag color="geekblue">回测 → walkforward → 启用</Tag></span>}>
      {items.some((a) => a.runtime?.error) && (
        <Alert
          type="error" showIcon style={{ marginBottom: 12 }}
          message="有策略当前跑不起来"
          description="下面标红的配置无法产生信号——这不是「今天没信号」。展开可看具体原因；在修好之前它不会再有任何信号。"
        />
      )}
      {items.length === 0 ? (
        <Empty description="还没有启用任何策略。到「策略」页跑完回测与 walkforward 后即可启用。" />
      ) : (
        <Table
          size="small" rowKey="id" pagination={false} columns={cols} dataSource={items}
          expandable={{
            expandedRowRender: (a) => <EffectiveParams rt={a.runtime} />,
            rowExpandable: (a) => Boolean(a.runtime),
          }}
        />
      )}
      {orders.length > 0 && (
        <>
          <div style={{ margin: '16px 0 8px' }}>
            <Text strong>自动下单流水</Text>{' '}
            <Text type="secondary" style={{ fontSize: 12 }}>
              被风控拦下的也在此列出——否则「今天为什么没下单」只能翻日志
            </Text>
          </div>
          <Table size="small" rowKey="id" pagination={{ pageSize: 5 }}
            columns={orderCols} dataSource={orders} />
        </>
      )}
    </Card>
  );
}

export default function RunningStrategiesPage() {
  const [data, setData] = useState<{ reference_day: string; strategies: LiveStrategy[] } | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [pushing, setPushing] = useState(false);
  const [activations, setActivations] = useState<Activation[]>([]);
  const [orders, setOrders] = useState<AutoOrder[]>([]);
  const [editing, setEditing] = useState<Activation | null>(null);

  const load = useCallback(() => {
    setLoading(true);
    setError('');
    getLiveSignals()
      .then(setData)
      .catch(() => setError('读取信号失败，请确认后端已启动'))
      .finally(() => setLoading(false));
    // 启用态与信号各自独立取：其中一个失败不该让另一个也空着
    // with_runtime：要的是**实际生效**的参数与资金，不是启用时存下的快照
    getActivations(false, true).then(setActivations).catch(() => setActivations([]));
    getAutoOrders(20).then(setOrders).catch(() => setOrders([]));
  }, []);

  useEffect(load, [load]);

  const handlePush = () => {
    Modal.confirm({
      title: '立即推送到 Telegram？',
      content: '会按当前开关状态发送一次，已关闭推送的策略会被跳过。',
      okText: '推送', cancelText: '取消',
      onOk: async () => {
        setPushing(true);
        try {
          const results = await pushSignalsNow();
          const sent = Object.values(results).filter((v) => v === 'sent').length;
          const skipped = Object.values(results).filter((v) => v === 'skipped_disabled').length;
          message.success(`已推送 ${sent} 条${skipped ? `，跳过 ${skipped} 条（开关关闭）` : ''}`);
        } catch {
          message.error('推送失败，请查看服务端日志');
        } finally {
          setPushing(false);
        }
      },
    });
  };

  if (loading && !data) {
    return <div style={{ textAlign: 'center', padding: 48 }}><Spin size="large" /></div>;
  }

  return (
    <div>
      <Row justify="space-between" align="middle" style={{ marginBottom: 16 }}>
        <Col>
          <Text type="secondary">
            每个交易日 17:00 自动计算{data ? ` · 最近交易日 ${data.reference_day}` : ''}
          </Text>
        </Col>
        <Col>
          <Button icon={<ReloadOutlined />} onClick={load} loading={loading} style={{ marginRight: 8 }}>
            刷新
          </Button>
          <Button type="primary" icon={<SendOutlined />} onClick={handlePush} loading={pushing}>
            立即推送
          </Button>
        </Col>
      </Row>

      {error && <Alert type="error" showIcon message={error} style={{ marginBottom: 16 }} />}

      <ActivationsCard items={activations} orders={orders} onChanged={load}
        onEdit={setEditing} />

      {editing && (
        <ActivateModal
          open onClose={() => setEditing(null)} onDone={load}
          strategyId={editing.strategy_id} ticker={editing.ticker}
          params={editing.params} activation={editing}
        />
      )}

      {(data?.strategies ?? []).map((s) => (
        <StrategyCard key={s.key} s={s} onChanged={load} />
      ))}

      {data && data.strategies.length === 0 && <Empty description="没有运行中的信号策略" />}
    </div>
  );
}
