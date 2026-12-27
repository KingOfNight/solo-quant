import { useEffect, useState } from 'react';
import {
  Alert, DatePicker, Form, Input, InputNumber, Modal, Radio, Select, Switch, Tag,
  Typography, message,
} from 'antd';
import dayjs, { type Dayjs } from 'dayjs';
import {
  activateStrategy,
  type Activation, type ActivatePayload, type EffectiveParam,
} from '../api/client';

const { Text } = Typography;

interface Props {
  open: boolean;
  onClose: () => void;
  onDone?: () => void;
  strategyId: string;
  ticker: string;
  params: Record<string, unknown>;
  /** walkforward 作业 id 与判定；auto 模式要求判定为 PASS */
  wfJobId?: number | null;
  wfVerdict?: string | null;
  backtestId?: number | null;
  /**
   * 传入即为**编辑模式**：回填现有配置并开放参数表单。
   *
   * 与其新写一个 EditModal，不如让这个组件两用——字段完全相同，复制一份必然
   * 漂移。本项目已经在 next_day_signal_bt.py 上吃过一次「同一件事两套实现悄悄
   * 分家」的亏，live_signal.py 就是为了修那个才写的。
   */
  activation?: Activation | null;
}

/** A 股无法经 IB 下单——前端也要拦，别让人填完一堆参数才被后端拒绝。 */
const isAShare = (t: string) => /\.(SH|SZ|BJ)$/i.test((t || '').trim());

/** 只保留与策略默认值不同的项。存"我特意改过什么"而不是整份快照，
 *  与创建流程（存 walkforward 的 best_params）保持同一套语义。 */
function diffFromDefaults(vals: Record<string, unknown>,
                          schema: EffectiveParam[]): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const p of schema) {
    const v = vals?.[p.arg];
    if (v !== undefined && v !== null && v !== p.default) out[p.arg] = v;
  }
  return out;
}

export default function ActivateModal({
  open, onClose, onDone, strategyId, ticker, params,
  wfJobId, wfVerdict, backtestId, activation,
}: Props) {
  const [form] = Form.useForm();
  const [mode, setMode] = useState<'manual' | 'auto'>('manual');
  const [saving, setSaving] = useState(false);
  const [paramsDirty, setParamsDirty] = useState(false);

  const editing = Boolean(activation);
  const schema = activation?.runtime?.params_effective ?? [];
  const aShare = isAShare(ticker);
  // 编辑时沿用启用当初记下的判定——它是这条配置的既有凭证
  const verdict = editing ? activation?.wf_verdict ?? null : wfVerdict ?? null;
  const wfPassed = verdict === 'PASS';
  const autoAllowed = !aShare && wfPassed;

  useEffect(() => {
    if (!open) return;
    setParamsDirty(false);
    form.resetFields();
    if (activation) {
      setMode(activation.mode);
      form.setFieldsValue({
        holding_shares: activation.holding_shares,
        available_cash: activation.available_cash,
        replay_start: activation.replay_start ? dayjs(activation.replay_start) : null,
        ib_account: activation.ib_account,
        max_order_value: activation.max_order_value ?? 5000,
        max_orders_per_day: activation.max_orders_per_day ?? 3,
        whitelist: activation.whitelist || ticker,
        params: Object.fromEntries(schema.map((p) => [p.arg, p.value])),
      });
    } else {
      setMode('manual');
    }
    // schema 由 activation 派生，无需单独作为依赖
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, activation, form, ticker]);

  const submit = async () => {
    const v = await form.validateFields();
    setSaving(true);
    try {
      const payload: ActivatePayload = {
        strategy_id: strategyId, ticker, mode,
        params: editing
          ? diffFromDefaults((v.params ?? {}) as Record<string, unknown>, schema)
          : params,
        wf_job_id: (editing ? activation?.wf_job_id : wfJobId) ?? null,
        backtest_id: (editing ? activation?.backtest_id : backtestId) ?? null,
        holding_shares: v.holding_shares, available_cash: v.available_cash,
        replay_start: (v.replay_start as Dayjs)?.format('YYYY-MM-DD') ?? null,
      };
      if (mode === 'auto') {
        payload.ib_account = v.ib_account;
        payload.max_order_value = v.max_order_value;
        payload.max_orders_per_day = v.max_orders_per_day;
        payload.whitelist = v.whitelist || ticker;
      }
      await activateStrategy(payload);
      message.success(editing ? `${strategyId} @ ${ticker} 已保存（仍处于暂停中）`
        : `${strategyId} @ ${ticker} 已启用（${mode === 'auto' ? '自动下单' : '手动提醒'}）`);
      onDone?.();
      onClose();
    } catch (e: unknown) {
      const err = e as { response?: { status?: number; data?: { detail?: string } } };
      // 409 不是"填错了"，是操作顺序问题——文案要说清下一步做什么
      if (err?.response?.status === 409) {
        message.warning('该配置正在运行中，请先在列表里暂停它再编辑');
      } else {
        message.error(err?.response?.data?.detail || (editing ? '保存失败' : '启用失败'));
      }
    } finally {
      setSaving(false);
    }
  };

  return (
    <Modal
      title={`${editing ? '编辑' : '启用'}策略：${strategyId} @ ${ticker}`}
      open={open} onCancel={onClose} onOk={submit}
      confirmLoading={saving} okText={editing ? '保存' : '启用'} cancelText="取消" width={560}
    >
      {editing ? (
        <Alert
          type="info" showIcon style={{ marginBottom: 16 }}
          message="保存后仍保持暂停"
          description="确认参数无误后，回列表里手动启用。这样你可以先看一眼新配置下的信号是否符合预期。"
        />
      ) : (
        <Alert
          type={wfPassed ? 'success' : 'warning'}
          showIcon style={{ marginBottom: 16 }}
          message={
            <span>
              walkforward 稳健性判定：<Tag color={wfPassed ? 'green' : 'orange'}>
                {verdict ?? '未跑'}
              </Tag>
              {!wfPassed && ' 自动下单要求 PASS，当前只能选手动提醒。'}
            </span>
          }
        />
      )}
      {aShare && (
        <Alert
          type="info" showIcon style={{ marginBottom: 16 }}
          message="A 股无法通过 IB 下单，只能选手动提醒，由你在券商执行。"
        />
      )}

      <Form form={form} layout="vertical" initialValues={{
        ib_account: 'paper', max_order_value: 5000, max_orders_per_day: 3, whitelist: ticker,
        holding_shares: 0, available_cash: 100000,
        replay_start: dayjs().subtract(2, 'year'),
      }}>
        <Alert
          type="warning" showIcon style={{ marginBottom: 16 }}
          message="持仓与资金必须如实填写"
          description="信号是把策略按你的资金从历史起点重放出来的。实测同一天，起始 2 万时无信号、10 万时给出卖出 330 股——资金填错，推给你的是别人的账户该怎么做。"
        />
        <Form.Item name="holding_shares" label="当前持股数"
          rules={[{ required: true, message: '必填，没有就填 0' }]}
          extra="用于判断卖出信号是平仓还是开空，也用于核对模型持仓与你的实际是否一致。">
          <InputNumber min={0} style={{ width: '100%' }} addonAfter="股" />
        </Form.Item>
        <Form.Item name="replay_start" label="策略执行起始日"
          rules={[{ required: true, message: '必填' }]}
          extra="从这天起重放策略以得出今日信号。实测同一天：自 2024-01-01 起重放给出卖出 330 股，自 2006 年起则无信号——填你实际开始执行该策略的日期。">
          <DatePicker style={{ width: '100%' }} />
        </Form.Item>
        <Form.Item name="available_cash" label="可投入资金"
          rules={[{ required: true, message: '必填' }]}
          extra="该标的上你愿意投入的现金。与持股市值之和即为重放用的总资金。">
          <InputNumber min={0} style={{ width: '100%' }} addonAfter="元" />
        </Form.Item>

        {editing && schema.length > 0 && (
          <>
            <Text strong>策略参数</Text>
            <div style={{ marginBottom: 8 }}>
              <Text type="secondary" style={{ fontSize: 12 }}>
                留在默认值的不会被记录为改动。
              </Text>
            </div>
            {paramsDirty && mode === 'auto' && (
              <Alert
                type="warning" showIcon style={{ marginBottom: 12 }}
                message="参数已改，原 walkforward 判定不再适用"
                description={
                  <span>
                    那个 <Tag color="green">PASS</Tag> 是按**改动前**的参数跑出来的，
                    拿它给新参数背书等于没验证过就上真钱。请改回原值、
                    重跑 walkforward，或把执行方式改为「手动提醒」后保存。
                  </span>
                }
              />
            )}
            {schema.map((p) => (
              <Form.Item
                key={p.arg} name={['params', p.arg]}
                label={<span>{p.label} <Text type="secondary" style={{ fontSize: 12 }}>
                  <code>{p.arg}</code> · 默认 {String(p.default)}
                </Text></span>}
                valuePropName={p.type === 'bool' ? 'checked' : 'value'}
              >
                {p.type === 'bool'
                  ? <Switch onChange={() => setParamsDirty(true)} />
                  : <InputNumber
                      style={{ width: '100%' }}
                      min={p.min ?? undefined} max={p.max ?? undefined}
                      step={p.type === 'int' ? 1 : 0.01}
                      precision={p.type === 'int' ? 0 : undefined}
                      onChange={() => setParamsDirty(true)}
                    />}
              </Form.Item>
            ))}
          </>
        )}

        <Form.Item label="执行方式">
          <Radio.Group value={mode} onChange={(e) => setMode(e.target.value)}>
            <Radio.Button value="manual">手动下单（仅 Telegram 提醒）</Radio.Button>
            <Radio.Button value="auto" disabled={!autoAllowed}>自动下单（经 IB）</Radio.Button>
          </Radio.Group>
          <div style={{ marginTop: 6 }}>
            <Text type="secondary" style={{ fontSize: 12 }}>
              {mode === 'auto'
                ? '信号产生后自动下限价单，成交与拦截都会推 Telegram。'
                : '信号产生后只推 Telegram，由你自己下单。'}
            </Text>
          </div>
        </Form.Item>

        {mode === 'auto' && (
          <>
            <Form.Item name="ib_account" label="IB 账户"
              extra="建议先用 paper 模拟盘跑通并观察若干天，再切正式盘。">
              <Select options={[
                { value: 'paper', label: 'paper（模拟盘，推荐先用）' },
                { value: 'live', label: 'live（正式盘，真实资金）' },
              ]} />
            </Form.Item>
            <Form.Item name="max_order_value" label="单笔金额上限"
              rules={[{ required: true, message: '必填——留空等于没有上限' }]}
              extra="超过即拒绝并告警，挡住数量算错导致的巨额订单。">
              <InputNumber min={1} style={{ width: '100%' }} addonAfter="USD" />
            </Form.Item>
            <Form.Item name="max_orders_per_day" label="每日下单笔数上限"
              rules={[{ required: true, message: '必填——留空等于没有上限' }]}
              extra="挡住逻辑抖动或死循环导致的反复下单。被拒绝的不计入。">
              <InputNumber min={1} style={{ width: '100%' }} addonAfter="笔/日" />
            </Form.Item>
            <Form.Item name="whitelist" label="标的白名单"
              extra="逗号分隔。不在名单内的一律拒绝，默认只含本标的。">
              <Input placeholder={ticker} />
            </Form.Item>
            <Alert
              type="warning" showIcon
              message="只下限价单（参考价 ±30bp），不使用市价单——流动性差或跳空时市价单可能以极差价格成交。"
            />
          </>
        )}
      </Form>
    </Modal>
  );
}
