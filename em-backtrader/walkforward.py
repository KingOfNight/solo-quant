"""通用 anchored walk-forward 引擎（纯计算，不依赖 DB 持久化）。

对任意 @strategy 装饰的 backtrader 策略类运行：按自然年切分，IS 从数据起点
累积到第 N-1 年末、OOS=第 N 年；每个 OOS 窗口仅用其之前的 IS 历史在参数网格上
按 IS 年化夏普选参，再到未见过的 OOS 段验证（喂全历史暖机、只切 OOS 段计指标）。

输出逐 split 明细 + 跨窗口汇总 + 稳健性判定（PASS/WARN/FAIL），用于上实盘前
识别过拟合。判定标准见 _shortfalls：除了稳健，还必须跑赢同期买入持有。
"""
import contextlib
import datetime
import io
import itertools
import math
import os
import statistics
import sys
from typing import Dict, List, Optional

import backtrader as bt
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from crawler.db.database import query_prices  # noqa: E402

MAX_GRID_COMBOS = 64

# 稳健性判定阈值
_PASS_OOS_MEDIAN_SHARPE = 0.3
_PASS_POSITIVE_RATIO = 0.55
_PASS_IS_OOS_GAP = 0.5
_MIN_OOS_WINDOWS = 4  # 少于此数则置信度低


def _dividends(ticker: str) -> Dict[datetime.date, float]:
    """A 股 {除权日: 每股派息}。库里是不复权价，不把分红加回来会系统性低估收益。

    非 A 股返回空：策略和买入持有两边都只按价格算，口径仍然一致。
    """
    if not ticker.upper().endswith(('.SH', '.SZ')):
        return {}
    from crawler.sources.akshare_dividend import fetch_dividends
    out: Dict[datetime.date, float] = {}
    for d in fetch_dividends(ticker):
        out[d.ex_date] = out.get(d.ex_date, 0.0) + d.dps
    return out


def _with_dividends(strategy_cls, divs: Dict[datetime.date, float]):
    """让策略在除权日按持仓收到现金。自己会处理分红的策略（股息底仓）原样返回，避免重复计入。"""
    if not divs or hasattr(strategy_cls, '_credit_dividend'):
        return strategy_cls

    class _Paid(strategy_cls):
        def next(self):
            dps = divs.get(self.data.datetime.date(0))
            if dps and self.position.size:
                self.broker.add_cash(self.position.size * dps)
            super().next()
    return _Paid


def _hold_curve(df, divs: Dict[datetime.date, float]) -> List[tuple]:
    """买入持有的 [(日期, 净值)]，股息再投。形状与 _ValRec 相同，可以直接交给 _metrics。"""
    out, value, prev = [], 1.0, None
    for ts, close in df['close'].items():
        if prev:
            value *= (close + divs.get(ts.date(), 0.0)) / prev
        out.append((ts.date(), value))
        prev = close
    return out


class _ValRec(bt.Analyzer):
    """逐 bar 记录 (date, 组合净值)。"""
    def start(self):
        self.vals = []

    def next(self):
        self.vals.append((self.strategy.data.datetime.date(0),
                          self.strategy.broker.getvalue()))

    def get_analysis(self):
        return self.vals


def _cast(meta: dict, v):
    return int(round(v)) if meta.get('type') == 'int' else float(v)


def _run_window(df, from_str, to_str, strategy_cls, params, cash, commission, ticker=''):
    cer = bt.Cerebro()
    cer.adddata(bt.feeds.PandasData(
        dataname=df,
        name=ticker,             # 股息底仓策略靠它取分红与预热数据，不带就等于没有股息
        fromdate=datetime.datetime.strptime(from_str, '%Y-%m-%d'),
        todate=datetime.datetime.strptime(to_str, '%Y-%m-%d'),
    ))
    cer.addstrategy(strategy_cls, **params)
    cer.broker.setcash(cash)
    cer.broker.setcommission(commission=commission)
    # 与 run_strategy_cli 对齐：默认 95% 仓位 sizer（策略若显式 self.buy(size=...) 则此项被忽略）
    cer.addsizer(bt.sizers.PercentSizer, percents=95)
    cer.addanalyzer(_ValRec, _name='v')
    # 策略适配层的 self.log 会逐笔 print，WF 跑几百次会刷屏；结果走 analyzer，屏蔽 stdout
    with contextlib.redirect_stdout(io.StringIO()):
        st = cer.run()[0]
    return st.analyzers.v.get_analysis()


def _metrics(vals, eval_from: datetime.date) -> Optional[dict]:
    pts = [(d, v) for d, v in vals if d >= eval_from]
    if len(pts) < 3:
        return None
    v0, v1 = pts[0][1], pts[-1][1]
    rets, prev, peak, maxdd = [], pts[0][1], pts[0][1], 0.0
    for _, v in pts[1:]:
        rets.append(v / prev - 1 if prev > 0 else 0.0)
        prev = v
        peak = max(peak, v)
        maxdd = min(maxdd, (v - peak) / peak * 100 if peak > 0 else 0.0)
    if len(rets) > 1 and statistics.pstdev(rets) > 0:
        sharpe = statistics.mean(rets) / statistics.pstdev(rets) * math.sqrt(252)
    else:
        sharpe = float('nan')
    return dict(total=(v1 / v0 - 1) * 100, sharpe=sharpe, dd=maxdd,
                days=(pts[-1][0] - pts[0][0]).days)


def _sortkey(m):
    if m is None or m['sharpe'] != m['sharpe']:  # None / nan
        return (-1e9, -1e9)
    return (m['sharpe'], m['total'])


def grid_combos(grid: Dict[str, list]) -> List[dict]:
    """{arg: [values]} → 笛卡尔积 list[dict]。总组合数超限抛 ValueError。"""
    keys = list(grid.keys())
    pools = [grid[k] for k in keys]
    total = 1
    for p in pools:
        total *= max(1, len(p))
    if total > MAX_GRID_COMBOS:
        raise ValueError(f'参数网格组合数 {total} 超过上限 {MAX_GRID_COMBOS}，请收窄网格')
    return [dict(zip(keys, combo)) for combo in itertools.product(*pools)]


def default_grid(param_schema: List[dict]) -> Dict[str, list]:
    """从策略 __param_schema__ 生成默认粗网格：前 3 个有界参数取 [min,default,max]，
    其余固定 default（≤27 组合）。"""
    grid, varied = {}, 0
    for p in param_schema:
        bounded = p.get('min') is not None and p.get('max') is not None
        if bounded and p.get('wf_sweep', True) and varied < 3:
            vals = sorted({_cast(p, p['min']), _cast(p, p['default']), _cast(p, p['max'])})
            grid[p['arg']] = vals
            varied += 1
        else:
            grid[p['arg']] = [_cast(p, p['default'])]
    return grid


def _shortfalls(summary: dict) -> List[str]:
    """没达到 PASS 的原因（给人看的句子），全部达标返回空列表。

    前三条看稳不稳，最后一条看值不值得：只看稳健性时，仓位很低的策略靠低波动就能拿到高夏普——
    工行深跌网格样本外每年只赚 1.35%，照样 PASS；而一直持有的策略，标的自己大涨也会 PASS。
    """
    if summary['oos_windows'] == 0:
        return ['没有可用的样本外窗口']
    out = []
    sharpe, gap = summary['oos_sharpe_median'], summary['is_oos_gap']
    mine, hold = summary['oos_cagr'], summary['hold_cagr']
    if sharpe is None or sharpe <= _PASS_OOS_MEDIAN_SHARPE:
        out.append(f'样本外夏普中位数 {sharpe}，需要高于 {_PASS_OOS_MEDIAN_SHARPE}')
    if summary['positive_ratio'] <= _PASS_POSITIVE_RATIO:
        out.append(f"只有 {summary['positive_ratio']:.0%} 的年份赚钱，需要超过 {_PASS_POSITIVE_RATIO:.0%}")
    if gap is None or gap >= _PASS_IS_OOS_GAP:
        out.append(f'样本内外夏普差 {gap}，需要小于 {_PASS_IS_OOS_GAP}（差距大说明过拟合）')
    if mine is None or hold is None or mine <= hold:
        out.append(f'样本外年化 {mine}%，没有跑赢直接买入持有的 {hold}%')
    return out


def _verdict(summary: dict) -> str:
    if summary['oos_windows'] == 0:
        return 'FAIL'
    if not _shortfalls(summary):
        return 'PASS'
    # 至少不糟（OOS 中位为正且过拟合落差不大）→ WARN，否则 FAIL
    if (summary['oos_sharpe_median'] is not None and summary['oos_sharpe_median'] > 0
            and summary['positive_ratio'] >= 0.5):
        return 'WARN'
    return 'FAIL'


def run_walkforward(strategy_cls, ticker: str, grid: Optional[Dict[str, list]] = None,
                    cash: float = 100_000.0, commission: float = 0.001,
                    start: str = '2015-01-01', end: Optional[str] = None) -> dict:
    """对单策略 + 单标的运行 anchored walk-forward。

    grid 为 {arg: [values]}；None 时用 default_grid（基于 __param_schema__）。
    返回 {ticker, grid, splits, summary, verdict}。
    """
    end = end or datetime.date.today().strftime('%Y-%m-%d')
    schema = getattr(strategy_cls, '__param_schema__', [])
    if grid is None:
        grid = default_grid(schema)
    combos = grid_combos(grid)

    df = query_prices(ticker, start=start, end=end, interval='1d')
    if df is None or df.empty:
        return dict(ticker=ticker, grid=grid, splits=[],
                    summary=_empty_summary(), verdict='FAIL', error='无数据')

    divs = _dividends(ticker)
    hold = _hold_curve(df, divs)
    strategy_cls = _with_dividends(strategy_cls, divs)

    data_start = df.index[0]
    start_str = data_start.strftime('%Y-%m-%d')
    sy0 = data_start.year
    end_year = datetime.datetime.strptime(end, '%Y-%m-%d').year

    splits = []
    for sy in range(sy0 + 2, end_year + 1):
        is_to = f'{sy-1}-12-31'
        oos_from = datetime.date(sy, 1, 1)
        oos_to = end if sy == end_year else f'{sy}-12-31'

        # IS 选参
        best, best_m = None, None
        for combo in combos:
            vals = _run_window(df, start_str, is_to, strategy_cls, combo, cash, commission, ticker)
            m = _metrics(vals, data_start.date())
            if best is None or _sortkey(m) > _sortkey(best_m):
                best, best_m = combo, m
        if best is None:
            continue

        # OOS 验证（全历史暖机，只切 OOS 段）
        vals = _run_window(df, start_str, oos_to, strategy_cls, best, cash, commission, ticker)
        oos = _metrics(vals, oos_from)
        if oos is None:
            continue
        # 截到策略实际跑到的最后一天：两边必须是同一段时间
        held = _metrics([p for p in hold if p[0] <= vals[-1][0]], oos_from)

        is_sharpe = best_m['sharpe'] if best_m and best_m['sharpe'] == best_m['sharpe'] else None
        splits.append(dict(
            oos_year=sy, params=best,
            is_sharpe=is_sharpe,
            oos_sharpe=None if oos['sharpe'] != oos['sharpe'] else round(oos['sharpe'], 3),
            oos_return=round(oos['total'], 2),
            oos_dd=round(oos['dd'], 2),
            oos_days=oos['days'],
            hold_return=round(held['total'], 2),
        ))

    summary = _summarize(splits)
    return dict(ticker=ticker, grid=grid, splits=splits,
                summary=summary, verdict=_verdict(summary))


def _empty_summary() -> dict:
    return dict(oos_windows=0, oos_return_mean=None, positive_ratio=0.0,
                oos_sharpe_mean=None, oos_sharpe_median=None,
                is_sharpe_mean=None, is_oos_gap=None, oos_cagr=None, hold_cagr=None,
                beat_ratio=0.0, low_confidence=True, reasons=['没有可用的样本外窗口'])


def _cagr(splits: List[dict], key: str) -> Optional[float]:
    """把各样本外窗口的收益连乘后年化（%）。不用各年收益的平均：一年翻十倍会把均值拉得没有意义。"""
    days = sum(s['oos_days'] for s in splits)
    growth = math.prod(1 + s[key] / 100 for s in splits)
    return round((growth ** (365.25 / days) - 1) * 100, 2) if days > 0 and growth > 0 else None


def _summarize(splits: List[dict]) -> dict:
    if not splits:
        return _empty_summary()
    oos_sh = [s['oos_sharpe'] for s in splits if s['oos_sharpe'] is not None]
    is_sh = [s['is_sharpe'] for s in splits if s['is_sharpe'] is not None]
    rets = [s['oos_return'] for s in splits]
    oos_mean = statistics.mean(oos_sh) if oos_sh else None
    is_mean = statistics.mean(is_sh) if is_sh else None
    out = dict(
        oos_windows=len(splits),
        oos_return_mean=round(statistics.mean(rets), 2) if rets else None,
        positive_ratio=round(sum(1 for r in rets if r > 0) / len(rets), 3),
        oos_sharpe_mean=round(oos_mean, 3) if oos_mean is not None else None,
        oos_sharpe_median=round(statistics.median(oos_sh), 3) if oos_sh else None,
        is_sharpe_mean=round(is_mean, 3) if is_mean is not None else None,
        is_oos_gap=round(is_mean - oos_mean, 3) if (is_mean is not None and oos_mean is not None) else None,
        oos_cagr=_cagr(splits, 'oos_return'),
        hold_cagr=_cagr(splits, 'hold_return'),
        beat_ratio=round(sum(1 for s in splits if s['oos_return'] > s['hold_return']) / len(splits), 3),
        low_confidence=len(splits) < _MIN_OOS_WINDOWS,
    )
    out['reasons'] = _shortfalls(out)
    return out
