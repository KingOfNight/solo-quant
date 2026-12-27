import axios from 'axios';

export const TOKEN_KEY = 'quant_token';
export const getToken = () => localStorage.getItem(TOKEN_KEY) || '';
export const setToken = (t: string) => localStorage.setItem(TOKEN_KEY, t);
export const clearToken = () => localStorage.removeItem(TOKEN_KEY);

const api = axios.create({ baseURL: '/api' });

api.interceptors.request.use((config) => {
  const t = getToken();
  if (t) config.headers['X-API-Token'] = t;
  return config;
});

api.interceptors.response.use(
  (res) => res,
  (err) => {
    if (err?.response?.status === 401) {
      clearToken();
      window.location.reload();
    }
    return Promise.reject(err);
  }
);

export async function verifyToken(token: string): Promise<boolean> {
  try {
    const { data } = await axios.get('/api/auth/check', {
      headers: { 'X-API-Token': token },
    });
    return !!data?.ok;
  } catch {
    return false;
  }
}

// ── 账号鉴权 ──────────────────────────────────────────────

export interface AuthResult {
  token: string;
  username: string;
}

function authErrMsg(err: unknown, fallback: string): string {
  const detail = (err as { response?: { data?: { detail?: string; error?: string } } })
    ?.response?.data;
  return detail?.detail || detail?.error || fallback;
}

export async function login(username: string, password: string): Promise<AuthResult> {
  try {
    const { data } = await axios.post<AuthResult>('/api/auth/login', { username, password });
    return data;
  } catch (err) {
    throw new Error(authErrMsg(err, '登录失败'));
  }
}

export async function register(
  username: string, password: string, inviteCode: string,
): Promise<AuthResult> {
  try {
    const { data } = await axios.post<AuthResult>('/api/auth/register', {
      username, password, invite_code: inviteCode,
    });
    return data;
  } catch (err) {
    throw new Error(authErrMsg(err, '注册失败'));
  }
}

export async function resetPassword(
  username: string, inviteCode: string, newPassword: string,
): Promise<AuthResult> {
  try {
    const { data } = await axios.post<AuthResult>('/api/auth/reset-password', {
      username, invite_code: inviteCode, new_password: newPassword,
    });
    return data;
  } catch (err) {
    throw new Error(authErrMsg(err, '重置失败'));
  }
}

export async function getMe(): Promise<{ username: string } | null> {
  try {
    const { data } = await api.get<{ username: string }>('/auth/me');
    return data;
  } catch {
    return null;
  }
}

export async function logout(): Promise<void> {
  try {
    await api.post('/auth/logout');
  } catch {
    /* 忽略：本地清 token 即可登出 */
  }
}

// ── Types ────────────────────────────────────────────────

export interface ParamMeta {
  arg: string;
  label: string;
  type: string;
  ui_type?: string;
  min?: number;
  max?: number;
  default: number | boolean;
  step?: number;
}

export interface StrategyMeta {
  id: string;
  label: string;
  latest_version?: number;
  status?: string;
  params: ParamMeta[];
}

export interface StrategyVersion {
  version: number;
  name: string;
  params_schema: ParamMeta[];
  changelog: string;
  status: string;
  created_at?: string;
  script_path?: string;
}

export interface StrategyDetail {
  strategy_id: string;
  versions: StrategyVersion[];
}

export interface StrategyConfig {
  config_name: string;
  config_version: number;
  strategy_version: number;
  params: Record<string, number | boolean>;
  note: string;
  created_at?: string;
}

export interface EquityPoint {
  date: string;
  value: number;
}

export interface BacktestResult {
  success: boolean;
  backtest_id?: number;
  metrics: Record<string, string>;
  raw_output: string;
  error?: string;
  equity_curve?: EquityPoint[];
  trades?: TradeSignal[];
}

export interface BatchBacktestRequest {
  requests: Parameters<typeof runBacktest>[0][];
}

export interface BatchBacktestResponse {
  results: BacktestResult[];
  truncated: boolean;
}

export interface TradeSignal {
  entry_date: string;
  entry_price: number;
  exit_date: string;
  /** 拿不到成交明细时为 null——后端不再用 0/开仓价充数 */
  exit_price: number | null;
  qty: number | null;
  direction: 'long' | 'short';
  pnl: number;
}

export interface BacktestJob {
  id: number;
  strategy_id: string;
  strategy_version: number;
  config_name?: string;
  config_version?: number;
  ticker: string;
  fromdate: string;
  todate: string;
  cash: number;
  commission: number;
  status: string;
  metrics: Record<string, string>;
  error?: string;
  created_at?: string;
  params_snapshot?: Record<string, number | boolean>;
  raw_output?: string;
  trades?: TradeSignal[];
}

export interface BacktestCompareItem {
  id: number;
  strategy_id: string;
  strategy_version: number;
  config_name?: string;
  params_snapshot: Record<string, number | boolean>;
  ticker: string;
  metrics: Record<string, string>;
  status: string;
}

export interface ScanResult {
  strategy_id: string;
  version: number;
  action: string;
}

export interface PriceRecord {
  datetime: string;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
}

// ── Strategy APIs ────────────────────────────────────────

export async function getStrategies(): Promise<StrategyMeta[]> {
  const { data } = await api.get<StrategyMeta[]>('/strategies');
  return data;
}

export async function getStrategyDetail(strategyId: string): Promise<StrategyDetail> {
  const { data } = await api.get<StrategyDetail>(`/strategies/${strategyId}`);
  return data;
}

export async function scanStrategies(): Promise<ScanResult[]> {
  const { data } = await api.post<ScanResult[]>('/strategies/scan');
  return data;
}

// ── Config APIs ──────────────────────────────────────────

export async function getConfigs(strategyId: string): Promise<StrategyConfig[]> {
  const { data } = await api.get<StrategyConfig[]>(`/strategies/${strategyId}/configs`);
  return data;
}

export async function createConfig(strategyId: string, body: {
  strategy_version: number;
  config_name: string;
  params: Record<string, number | boolean>;
  note?: string;
}): Promise<StrategyConfig> {
  const { data } = await api.post<StrategyConfig>(`/strategies/${strategyId}/configs`, body);
  return data;
}

export async function getConfigHistory(strategyId: string, configName: string): Promise<StrategyConfig[]> {
  const { data } = await api.get<StrategyConfig[]>(`/strategies/${strategyId}/configs/${configName}/history`);
  return data;
}

// ── Backtest APIs ────────────────────────────────────────

export async function runBacktest(params: {
  strategy_id: string;
  strategy_version?: number;
  ticker: string;
  fromdate: string;
  todate: string;
  cash: number;
  commission: number;
  params: Record<string, number>;
  config_name?: string;
  config_version?: number;
}): Promise<BacktestResult> {
  const { data } = await api.post<BacktestResult>('/backtest', params);
  return data;
}

export async function getBacktestHistory(filters?: {
  strategy_id?: string;
  ticker?: string;
}): Promise<BacktestJob[]> {
  const { data } = await api.get<BacktestJob[]>('/backtest/history', { params: filters });
  return data;
}

export async function getBacktestDetail(id: number): Promise<BacktestJob> {
  const { data } = await api.get<BacktestJob>(`/backtest/${id}`);
  return data;
}

export async function getBacktestCompare(ids: number[]): Promise<BacktestCompareItem[]> {
  const { data } = await api.get<BacktestCompareItem[]>('/backtest/compare', {
    params: { ids: ids.join(',') },
  });
  return data;
}

export async function getBacktestEquity(id: number): Promise<EquityPoint[]> {
  const { data } = await api.get<EquityPoint[]>(`/backtest/${id}/equity`);
  return data;
}

export async function runBatchBacktest(requests: Parameters<typeof runBacktest>[0][]): Promise<BatchBacktestResponse> {
  const { data } = await api.post<BatchBacktestResponse>('/backtest/batch', { requests });
  return data;
}

export async function deleteBacktest(id: number): Promise<{ deleted: number }> {
  const { data } = await api.delete<{ deleted: number }>(`/backtest/${id}`);
  return data;
}

export async function deleteBatchBacktests(ids: number[]): Promise<{ deleted: number }> {
  const { data } = await api.delete<{ deleted: number }>('/backtest/batch', { data: { ids } });
  return data;
}

// ── Data APIs ────────────────────────────────────────────

export async function getTickers(): Promise<string[]> {
  const { data } = await api.get<string[]>('/data/tickers');
  return data;
}

export async function getPrices(ticker: string, start: string, end: string,
                                interval: string = '1d'): Promise<PriceRecord[]> {
  const { data } = await api.get<PriceRecord[]>('/data/prices', {
    params: { ticker, start, end, interval },
  });
  return data;
}

export interface DataHealthItem {
  ticker: string;
  interval: string;
  last_bar: string | null;
  stale_days: number | null;
  status: 'fresh' | 'stale' | 'missing';
  gaps: string[];
  gap_count: number;
  gap_approx: boolean;
}

export async function getDataHealth(): Promise<DataHealthItem[]> {
  const { data } = await api.get<DataHealthItem[]>('/data/health');
  return data;
}

// ── Walk-forward APIs ────────────────────────────────────

export interface WalkforwardSplit {
  oos_year: number;
  params: Record<string, number>;
  is_sharpe: number | null;
  oos_sharpe: number | null;
  oos_return: number;
  oos_dd: number;
  /** 同一年直接买入持有的收益；2026-12 之前的作业没有 */
  hold_return?: number;
}

export interface WalkforwardSummary {
  oos_windows: number;
  oos_return_mean: number | null;
  positive_ratio: number;
  oos_sharpe_mean: number | null;
  oos_sharpe_median: number | null;
  is_sharpe_mean: number | null;
  is_oos_gap: number | null;
  low_confidence: boolean;
  /** 以下为 2026-12 新增，更早的作业没有 */
  oos_cagr?: number | null;
  hold_cagr?: number | null;
  beat_ratio?: number;
  reasons?: string[];
}

export interface WalkforwardJob {
  id: number;
  strategy_id: string;
  ticker: string;
  status: 'running' | 'completed' | 'failed';
  verdict: 'PASS' | 'WARN' | 'FAIL' | null;
  summary: WalkforwardSummary | null;
  splits: WalkforwardSplit[] | null;
  error: string | null;
  created_at: string;
}

export async function runWalkforward(strategyId: string, ticker: string,
                                     grid?: Record<string, number[]>): Promise<{ id: number }> {
  const { data } = await api.post<{ id: number }>('/walkforward', {
    strategy_id: strategyId, ticker, grid,
  });
  return data;
}

export async function getWalkforward(id: number): Promise<WalkforwardJob> {
  const { data } = await api.get<WalkforwardJob>(`/walkforward/${id}`);
  return data;
}

// ── 实盘净值历史 ─────────────────────────────────────────

export interface LiveHistoryPoint {
  ts: string;
  net_liquidation: number | null;
  drawdown_pct: number;
  unrealized_pnl: number | null;
}

export async function getLiveHistory(days = 90): Promise<LiveHistoryPoint[]> {
  const { data } = await api.get<LiveHistoryPoint[]>('/portfolio/history', { params: { days } });
  return data;
}

// ── Portfolio APIs ───────────────────────────────────────

export interface AccountSummary {
  id: string;
  currency: string;
  net_liquidation: number;
  total_cash: number;
  available_funds: number;
  buying_power: number;
  gross_position_value: number;
  maint_margin: number;
  unrealized_pnl: number;
  realized_pnl: number;
  excess_liquidity: number;
  cushion: number;
}

export interface PortfolioPosition {
  symbol: string;
  conid: number;
  qty: number;
  avg_cost: number;
  market_price: number;
  market_value: number;
  unrealized_pnl: number;
  pnl_pct: number;
  weight_pct: number;
}

export interface PortfolioTotals {
  total_unrealized_pnl: number;
  total_market_value: number;
  position_count: number;
}

export interface PortfolioSnapshot {
  account: AccountSummary;
  positions: PortfolioPosition[];
  totals: PortfolioTotals;
}

export async function getPortfolioSnapshot(): Promise<PortfolioSnapshot> {
  const { data } = await api.get<PortfolioSnapshot>('/portfolio/snapshot');
  return data;
}

// ── IB APIs ──────────────────────────────────────────────

export interface OpenOrder {
  orderId: number;
  symbol: string;
  action: string;
  totalQuantity: number;
  orderType: string;
  lmtPrice: number;
  status: string;
}

export interface Execution {
  execId: string;
  orderId: number;
  symbol: string;
  secType: string;
  exchange: string;
  side: string;      // BOT / SLD
  shares: number;
  price: number;
  time: string;      // 'YYYYMMDD HH:MM:SS zone'
  account: string;
  cumQty: number;
  avgPrice: number;
}

export interface IBBar {
  date: string;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
}

export async function getAccounts(): Promise<unknown[]> {
  const { data } = await api.get('/ib/accounts');
  return data;
}

export async function getPositions(accountId: string): Promise<unknown[]> {
  const { data } = await api.get('/ib/positions', { params: { account_id: accountId } });
  return data;
}

export async function getOpenOrders(): Promise<OpenOrder[]> {
  const { data } = await api.get<OpenOrder[]>('/ib/orders');
  return data;
}

export async function getExecutions(symbol?: string): Promise<Execution[]> {
  const { data } = await api.get<Execution[]>('/ib/executions', { params: symbol ? { symbol } : {} });
  return data;
}

export async function getIBBars(symbol: string, interval: string = '1d', duration: string = '1 Y'): Promise<IBBar[]> {
  const { data } = await api.get<IBBar[]>('/ib/bars', { params: { symbol, interval, duration } });
  return data;
}

// ── 通知开关 ──────────────────────────────────────────────

export interface NotifyFlag {
  label: string;
  enabled: boolean;
}

export type NotifyFlags = Record<string, NotifyFlag>;

export const getNotifyFlags = () =>
  api.get<{ flags: NotifyFlags }>('/settings/notify').then((r) => r.data.flags);

export const setNotifyFlag = (key: string, enabled: boolean) =>
  api.put<{ ok: boolean; flags: NotifyFlags }>('/settings/notify', { key, enabled })
    .then((r) => r.data.flags);

// ── 运行中信号策略 ────────────────────────────────────────

export interface SignalDetail {
  label: string;
  value: string;
}

export interface SignalItem {
  ticker: string;
  name: string;
  ok: boolean;
  reason?: string;
  date?: string;
  price?: number;
  action?: string;
  action_label?: string;
  detail?: SignalDetail[];
  suggestion?: string | null;
}

export interface LiveStrategy {
  key: string;
  name: string;
  /** timing=择时（买/卖/观望），position=仓位管理（占比与调仓）——两类性质不同 */
  kind: 'timing' | 'position';
  notify_key: string;
  notify_enabled: boolean;
  headline: string;
  /** 这类信号什么时候才推送；没有特殊规则的不带 */
  note?: string;
  signal_date: string | null;
  stale: boolean;
  items: SignalItem[];
  error?: string;
}

export const getLiveSignals = () =>
  api.get<{ reference_day: string; strategies: LiveStrategy[] }>('/signals/live')
    .then((r) => r.data);

export const pushSignalsNow = () =>
  api.post<{ results: Record<string, string> }>('/signals/push').then((r) => r.data.results);

// ── 策略启用 ──────────────────────────────────────────────

/** 一个参数的**实际生效值**：策略默认值被启用快照覆盖后的结果。 */
export interface EffectiveParam {
  arg: string;
  label: string;
  type: string | null;
  default: unknown;
  value: unknown;
  /** 与默认值不同 */
  overridden: boolean;
  /** 策略不认识这个参数——执行时会直接抛错，必须显眼 */
  unknown?: boolean;
  min: number | null;
  max: number | null;
}

/** 运行时视图：这条配置现在到底拿什么在跑（与表里存的不是一回事）。 */
export interface ActivationRuntime {
  params_effective: EffectiveParam[];
  /** 加载器实际会加载的版本，未必等于启用时记下的 strategy_version */
  strategy_version_running: number | null;
  /** 真正喂给回测引擎的总资金 = 可用资金 + 持股 × 最新价 */
  capital: number | null;
  capital_note: string;
  /** 未填持仓与资金，按虚构账户重放——信号与你的账户无关 */
  capital_is_fallback: boolean;
  data: { start?: string | null; end?: string | null; bars?: number;
          last_price?: number | null };
  /** 非空表示这条策略现在跑不起来 */
  error: string | null;
}

export interface Activation {
  id: number;
  strategy_id: string;
  ticker: string;
  mode: 'manual' | 'auto';
  status: 'active' | 'paused';
  params: Record<string, unknown>;
  wf_job_id: number | null;
  wf_verdict: string | null;
  backtest_id: number | null;
  ib_account: string;
  max_order_value: number | null;
  max_orders_per_day: number | null;
  whitelist: string | null;
  holding_shares: number;
  available_cash: number;
  replay_start: string | null;
  /** A 股为 false —— 无法经 IB 下单，只能手动 */
  ib_tradable: boolean;
  /** 仅当请求 with_runtime 时存在 */
  runtime?: ActivationRuntime;
  created_at: string;
  updated_at: string;
}

export interface AutoOrder {
  id: number;
  activation_id: number;
  trade_date: string;
  ticker: string;
  action: string;
  qty: number;
  limit_price: number | null;
  ib_account: string | null;
  ib_order_id: number | null;
  /** placed=已提交 / rejected=被风控拦下 / error=下单异常 */
  status: string;
  reason: string | null;
  created_at: string;
}

export interface ActivatePayload {
  strategy_id: string;
  ticker: string;
  mode: 'manual' | 'auto';
  params?: Record<string, unknown>;
  wf_job_id?: number | null;
  backtest_id?: number | null;
  ib_account?: string;
  max_order_value?: number | null;
  max_orders_per_day?: number | null;
  whitelist?: string | null;
  holding_shares?: number;
  available_cash?: number;
  replay_start?: string | null;
}

export const getActivations = (onlyActive = false, withRuntime = false) =>
  api.get<{ activations: Activation[] }>('/activations',
    { params: { only_active: onlyActive, with_runtime: withRuntime } })
    .then((r) => r.data.activations);

export const activateStrategy = (payload: ActivatePayload) =>
  api.post<{ ok: boolean; activation: Activation }>('/activations', payload)
    .then((r) => r.data.activation);

export const setActivationStatus = (strategy_id: string, ticker: string,
                                    status: 'active' | 'paused') =>
  api.put<{ ok: boolean; activation: Activation }>('/activations/status',
    { strategy_id, ticker, status }).then((r) => r.data.activation);

export const deactivateStrategy = (strategy_id: string, ticker: string) =>
  api.delete('/activations', { params: { strategy_id, ticker } }).then((r) => r.data);

export const getAutoOrders = (limit = 50) =>
  api.get<{ orders: AutoOrder[] }>('/activations/orders', { params: { limit } })
    .then((r) => r.data.orders);
