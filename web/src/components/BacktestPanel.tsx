import { useEffect, useRef, useState } from 'react';
import { Select, InputNumber, Button, Slider, Card, Statistic, Alert, Collapse, Switch, Space, Table, Divider } from 'antd';
import { PlusOutlined, DeleteOutlined, ImportOutlined } from '@ant-design/icons';
import { runBacktest, runBatchBacktest, getTickers } from '../api/client';
import type { StrategyVersion, StrategyConfig, BacktestResult, ParamMeta, EquityPoint, TradeSignal } from '../api/client';
import EquityChart from './EquityChart';
import type { EquitySeries } from './EquityChart';
import DrawdownChart from './DrawdownChart';
import WalkforwardPanel from './WalkforwardPanel';
import DateRangePicker from './DateRangePicker';
import { BACKTEST_DEFAULT_RANGE, BACKTEST_RANGE_PRESETS } from './dateRanges';
import type { DateRange } from './dateRanges';
import { useIsMobile } from '../hooks/useResponsive';

export interface BacktestPreset {
  version: number;
  config?: StrategyConfig;
  seq: number;   // 每次点击递增，保证重复点同一配置也能触发
}

interface Props {
  strategyId: string;
  versions: StrategyVersion[];
  configs: StrategyConfig[];
  preset?: BacktestPreset | null;
  onPresetConsumed?: () => void;   // 应用后通知父页清空，避免面板重挂载时误触发
}

const schemaDefaults = (schema: ParamMeta[]): Record<string, number> => {
  const defaults: Record<string, number> = {};
  schema.forEach((p) => { defaults[p.arg] = p.default as number; });
  return defaults;
};

export default function BacktestPanel({ strategyId, versions, configs, preset, onPresetConsumed }: Props) {
  const isMobile = useIsMobile();
  const containerRef = useRef<HTMLDivElement>(null);
  const [selectedVersion, setSelectedVersion] = useState<number>(0);
  const [selectedConfig, setSelectedConfig] = useState<string | undefined>();
  const [tickers, setTickers] = useState<string[]>([]);
  const [selectedTickers, setSelectedTickers] = useState<string[]>(['USO']);
  const [batchMode, setBatchMode] = useState(false);
  const [dates, setDates] = useState<DateRange>(BACKTEST_DEFAULT_RANGE());
  const [cash, setCash] = useState(100000);
  const [commission, setCommission] = useState(0.001);
  const [paramGroups, setParamGroups] = useState<Record<string, number>[]>([{}]);
  const [currentSchema, setCurrentSchema] = useState<ParamMeta[]>([]);
  const [result, setResult] = useState<BacktestResult | null>(null);
  const [batchResults, setBatchResults] = useState<BacktestResult[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    getTickers().then(setTickers).catch(() => setTickers(['USO']));
  }, []);

  // 换策略 / 版本列表加载后初始化：取 active 版本并填默认参数
  useEffect(() => {
    setResult(null);
    setBatchResults([]);
    setError('');
    setSelectedConfig(undefined);
    const target = versions.find((v) => v.status === 'active')?.version
      ?? versions[0]?.version ?? 0;
    setSelectedVersion(target);
    const v = versions.find((vv) => vv.version === target);
    setCurrentSchema(v ? v.params_schema : []);
    setParamGroups([v ? schemaDefaults(v.params_schema) : {}]);
  }, [strategyId, versions]);

  const handleVersionChange = (version: number) => {
    setSelectedVersion(version);
    setSelectedConfig(undefined);
    const v = versions.find((vv) => vv.version === version);
    if (v) {
      setCurrentSchema(v.params_schema);
      setParamGroups([schemaDefaults(v.params_schema)]);
    }
  };

  const handleConfigSelect = (configName: string | undefined) => {
    setSelectedConfig(configName);
    if (!configName) return;
    const cfg = configs.find((c) => c.config_name === configName);
    if (!cfg) return;
    setSelectedVersion(cfg.strategy_version);
    const v = versions.find((vv) => vv.version === cfg.strategy_version);
    if (v) setCurrentSchema(v.params_schema);
    setParamGroups([cfg.params as Record<string, number>]);
  };

  const addParamGroup = () => {
    setParamGroups((prev) => [...prev, schemaDefaults(currentSchema)]);
  };

  const removeParamGroup = (index: number) => {
    setParamGroups((prev) => prev.filter((_, i) => i !== index));
  };

  const updateParamGroup = (index: number, key: string, value: number) => {
    setParamGroups((prev) => prev.map((g, i) => i === index ? { ...g, [key]: value } : g));
  };

  const loadAllConfigs = () => {
    if (configs.length === 0) return;
    setParamGroups(configs.map((c) => c.params as Record<string, number>));
  };

  const isBatch = batchMode && (selectedTickers.length > 1 || paramGroups.length > 1);
  const taskCount = selectedTickers.length * paramGroups.length;

  // 参数化的执行入口：手动运行与 preset 自动运行共用，preset 路径传显式值不依赖 setState 时序
  const runWith = async (args: {
    version: number;
    groups: Record<string, number>[];
    configName?: string;
    tickerList: string[];
    batch: boolean;
  }) => {
    setLoading(true);
    setError('');
    setResult(null);
    setBatchResults([]);

    try {
      const fromdate = dates[0].format('YYYY-MM-DD');
      const todate = dates[1].format('YYYY-MM-DD');
      if (args.batch) {
        const requests = args.tickerList.flatMap((t) =>
          args.groups.map((params) => ({
            strategy_id: strategyId,
            strategy_version: args.version,
            ticker: t,
            fromdate,
            todate,
            cash,
            commission,
            params,
            config_name: args.configName,
          }))
        );
        const resp = await runBatchBacktest(requests);
        setBatchResults(resp.results);
        if (resp.truncated) setError('批量回测超时，部分任务未执行');
      } else {
        const res = await runBacktest({
          strategy_id: strategyId,
          strategy_version: args.version,
          ticker: args.tickerList[0] || 'USO',
          fromdate,
          todate,
          cash,
          commission,
          params: args.groups[0] || {},
          config_name: args.configName,
        });
        setResult(res);
        if (!res.success) setError(res.error || '回测未产生结果');
      }
    } catch (e: unknown) {
      const msg = e instanceof Error ? e.message : '回测请求失败';
      setError(msg);
    } finally {
      setLoading(false);
    }
  };

  const handleRun = () => runWith({
    version: selectedVersion,
    groups: paramGroups,
    configName: selectedConfig,
    tickerList: selectedTickers,
    batch: isBatch,
  });

  // 父页点「运行回测」：预填 + 滚动到面板 + 自动运行
  useEffect(() => {
    if (!preset) return;
    const v = versions.find((vv) => vv.version === preset.version);
    setSelectedVersion(preset.version);
    if (v) setCurrentSchema(v.params_schema);
    const groups = preset.config
      ? [preset.config.params as Record<string, number>]
      : [v ? schemaDefaults(v.params_schema) : {}];
    setParamGroups(groups);
    setSelectedConfig(preset.config?.config_name);
    containerRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' });
    runWith({
      version: preset.version,
      groups,
      configName: preset.config?.config_name,
      tickerList: selectedTickers,
      batch: false,
    });
    onPresetConsumed?.();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [preset?.seq]);

  // Build equity series for charts
  const equitySeries: EquitySeries[] = [];
  const singleEquity: EquityPoint[] = [];
  const singleTrades: TradeSignal[] = [];

  if (result?.success && result.equity_curve?.length) {
    equitySeries.push({ label: selectedTickers[0] || '回测', data: result.equity_curve });
    singleEquity.push(...result.equity_curve);
    if (result.trades?.length) singleTrades.push(...result.trades);
  }
  if (batchResults.length > 0) {
    batchResults.forEach((r, i) => {
      if (r.success && r.equity_curve?.length) {
        equitySeries.push({ label: `任务 ${i + 1}`, data: r.equity_curve });
      }
    });
  }

  // Build batch comparison table data
  const batchTableData = batchResults.map((r, i) => ({
    key: i,
    index: i + 1,
    backtest_id: r.backtest_id,
    success: r.success,
    error: r.error,
    ...r.metrics,
  }));

  return (
    <div ref={containerRef}>
      <div style={{ display: 'flex', flexDirection: isMobile ? 'column' : 'row', gap: 24, marginBottom: 24 }}>
        <div style={{ flex: 1 }}>
          <div style={{ display: 'flex', gap: 12, marginBottom: 12 }}>
            <div style={{ flex: 1 }}>
              <label>策略版本</label>
              <Select
                value={selectedVersion}
                onChange={handleVersionChange}
                style={{ width: '100%', marginTop: 4 }}
                options={versions.map((v) => ({
                  label: `v${v.version} (${v.status})`,
                  value: v.version,
                }))}
              />
            </div>
            <div style={{ flex: 1 }}>
              <label>加载配置</label>
              <Select
                value={selectedConfig}
                onChange={handleConfigSelect}
                allowClear
                placeholder="临时参数"
                style={{ width: '100%', marginTop: 4 }}
                options={configs.map((c) => ({
                  label: `${c.config_name} v${c.config_version}`,
                  value: c.config_name,
                }))}
              />
            </div>
          </div>
          <div style={{ marginBottom: 12 }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 4 }}>
              <label>回测标的</label>
              <Switch size="small" checked={batchMode} onChange={setBatchMode} checkedChildren="批量" unCheckedChildren="单次" />
            </div>
            <Select
              value={batchMode ? selectedTickers : selectedTickers[0]}
              onChange={(v) => setSelectedTickers(Array.isArray(v) ? v : [v])}
              mode={batchMode ? 'multiple' : undefined}
              style={{ width: '100%' }}
              options={tickers.map((t) => ({ label: t, value: t }))}
              placeholder={tickers.length ? '选择标的' : '暂无数据'}
            />
          </div>
          <div style={{ marginBottom: 12 }}>
            <label>回测区间</label>
            <div style={{ marginTop: 4 }}>
              <DateRangePicker
                value={dates}
                onChange={setDates}
                presets={BACKTEST_RANGE_PRESETS}
                style={{ width: '100%' }}
              />
            </div>
          </div>
          <div style={{ display: 'flex', gap: 12, marginBottom: 12 }}>
            <div style={{ flex: 1 }}>
              <label>初始资金 ($)</label>
              <InputNumber value={cash} onChange={(v) => v && setCash(v)} style={{ width: '100%', marginTop: 4 }} step={10000} />
            </div>
            <div style={{ flex: 1 }}>
              <label>手续费率</label>
              <InputNumber value={commission} onChange={(v) => v !== null && setCommission(v)} style={{ width: '100%', marginTop: 4 }} step={0.0005} />
            </div>
          </div>
        </div>

        <div style={{ flex: 1 }}>
          {paramGroups.map((params, groupIdx) => (
            <Card
              key={groupIdx}
              title={paramGroups.length > 1 ? `参数组 ${groupIdx + 1}` : '策略参数'}
              size="small"
              style={{ marginBottom: 8 }}
              extra={paramGroups.length > 1 && (
                <Button type="text" size="small" danger icon={<DeleteOutlined />} onClick={() => removeParamGroup(groupIdx)} />
              )}
            >
              {currentSchema.map((p) => (
                <div key={p.arg} style={{ marginBottom: 16 }}>
                  <label>{p.label}: {params[p.arg]}</label>
                  {p.ui_type === 'slider' || (p.min !== undefined && p.max !== undefined) ? (
                    <Slider
                      min={p.min}
                      max={p.max}
                      step={p.step ?? (p.type === 'int' ? 1 : 0.01)}
                      value={params[p.arg] ?? (p.default as number)}
                      onChange={(v) => updateParamGroup(groupIdx, p.arg, v)}
                    />
                  ) : (
                    <InputNumber
                      value={params[p.arg] ?? (p.default as number)}
                      onChange={(v) => v !== null && updateParamGroup(groupIdx, p.arg, v)}
                      step={p.step ?? 0.001}
                      style={{ width: '100%', marginTop: 4 }}
                    />
                  )}
                </div>
              ))}
            </Card>
          ))}
          {batchMode && (
            <Space style={{ marginTop: 8 }}>
              <Button icon={<PlusOutlined />} size="small" onClick={addParamGroup}>添加参数组</Button>
              {configs.length > 0 && (
                <Button icon={<ImportOutlined />} size="small" onClick={loadAllConfigs}>加载全部配置</Button>
              )}
            </Space>
          )}
        </div>
      </div>

      <Button type="primary" size="large" onClick={handleRun} loading={loading} disabled={versions.length === 0} style={{ marginBottom: 24 }}>
        {isBatch ? `批量回测（${taskCount} 个任务）` : '运行回测'}
      </Button>

      <WalkforwardPanel strategyId={strategyId} ticker={selectedTickers[0] || ''} />

      {error && <Alert title="回测失败" description={error} type="error" showIcon style={{ marginBottom: 16 }} />}

      {/* Single result */}
      {result?.success && (
        <Card title="回测结果" style={{ marginBottom: 16 }}>
          <div style={{ display: 'grid', gridTemplateColumns: isMobile ? 'repeat(2, 1fr)' : 'repeat(4, 1fr)', gap: 16 }}>
            {Object.entries(result.metrics).map(([key, value]) => (
              <Statistic key={key} title={key} value={value} />
            ))}
          </div>
        </Card>
      )}

      {/* Batch results table */}
      {batchResults.length > 0 && (
        <Card title="批量回测结果" style={{ marginBottom: 16 }}>
          <Table
            dataSource={batchTableData}
            size="small"
            pagination={false}
            scroll={{ x: 'max-content' }}
            columns={[
              { title: '#', dataIndex: 'index', width: 50 },
              { title: '状态', dataIndex: 'success', width: 60, render: (v: boolean) => v ? '✓' : '✗' },
              { title: '总收益率', dataIndex: '总收益率', ellipsis: true },
              { title: '夏普比率', dataIndex: '年化夏普比率', ellipsis: true },
              { title: '最大回撤', dataIndex: '最大回撤', ellipsis: true },
              { title: '总交易', dataIndex: '总交易次数', width: 80 },
              { title: '错误', dataIndex: 'error', ellipsis: true },
            ]}
          />
        </Card>
      )}

      {/* Charts */}
      {equitySeries.length > 0 && (
        <>
          <Divider />
          <EquityChart series={equitySeries} trades={singleTrades.length > 0 ? singleTrades : undefined} />
          {singleEquity.length > 0 && <DrawdownChart data={singleEquity} />}
          {batchResults.length > 0 && equitySeries.length === 1 && (
            <DrawdownChart data={equitySeries[0].data} />
          )}
        </>
      )}

      {result && (
        <Collapse
          style={{ marginTop: 16 }}
          items={[{ key: '1', label: '完整输出', children: <pre style={{ whiteSpace: 'pre-wrap', fontSize: 12 }}>{result.raw_output}</pre> }]}
        />
      )}
    </div>
  );
}
