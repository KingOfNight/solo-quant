"""walk-forward 引擎纯计算部分（em-backtrader/walkforward.py）单元测试。

不跑 backtrader / 不碰 DB，只测：指标计算 _metrics、判定 _verdict、
默认网格 default_grid（含 wf_sweep 排除）、组合展开 grid_combos 上限。
"""
import datetime
import os
import sys

import backtrader as bt
import pandas as pd
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'em-backtrader'))

import walkforward as wf  # noqa: E402
from walkforward import (  # noqa: E402
    _metrics, _summarize, _verdict, default_grid, grid_combos, MAX_GRID_COMBOS,
    _hold_curve, _run_window, _with_dividends,
)


def _vals(values, start='2024-01-01'):
    d0 = datetime.date.fromisoformat(start)
    return [(d0 + datetime.timedelta(days=i), v) for i, v in enumerate(values)]


# ── _metrics ────────────────────────────────────────────────

def test_metrics_total_return_and_drawdown():
    m = _metrics(_vals([100, 110, 99, 121]), datetime.date(2024, 1, 1))
    assert abs(m['total'] - 21.0) < 1e-9              # 100 → 121
    assert m['dd'] < 0                                 # 110 → 99 有回撤
    assert abs(m['dd'] - (99 - 110) / 110 * 100) < 1e-9


def test_metrics_requires_min_points_and_respects_eval_from():
    assert _metrics(_vals([100, 101]), datetime.date(2024, 1, 1)) is None
    # eval_from 晚于全部数据 → 无点可评
    assert _metrics(_vals([100, 101, 102]), datetime.date(2025, 1, 1)) is None


def test_metrics_flat_series_nan_sharpe():
    m = _metrics(_vals([100, 100, 100, 100]), datetime.date(2024, 1, 1))
    assert m['total'] == 0.0
    assert m['sharpe'] != m['sharpe']                  # NaN


# ── _verdict ────────────────────────────────────────────────

def _summary(splits):
    return _summarize(splits)


def _split(year, oos_sharpe, oos_return, is_sharpe=1.0, hold_return=0.0):
    return dict(oos_year=year, params={}, is_sharpe=is_sharpe,
                oos_sharpe=oos_sharpe, oos_return=oos_return, oos_dd=-5.0,
                oos_days=365, hold_return=hold_return)


def test_verdict_pass():
    splits = [_split(2020 + i, 0.8, 5.0, is_sharpe=0.9) for i in range(6)]
    assert _verdict(_summary(splits)) == 'PASS'


def test_verdict_fail_on_overfit_gap():
    # OOS 全负、IS 很高 → 过拟合特征，必须 FAIL
    splits = [_split(2020 + i, -0.5, -3.0, is_sharpe=2.0) for i in range(6)]
    assert _verdict(_summary(splits)) == 'FAIL'


def test_verdict_warn_middle_ground():
    # OOS 中位为正但不达 PASS 阈值（夏普 0.2 < 0.3）
    splits = ([_split(2020 + i, 0.2, 2.0, is_sharpe=0.4) for i in range(3)]
              + [_split(2023 + i, 0.2, -1.0, is_sharpe=0.4) for i in range(3)])
    v = _verdict(_summary(splits))
    assert v == 'WARN'


def test_verdict_fail_no_windows():
    assert _verdict(_summary([])) == 'FAIL'
    assert _summary([])['reasons']


def test_low_exposure_strategy_cannot_pass_on_sharpe_alone():
    """真实案例：工行深跌网格样本外夏普 0.67、六成年份赚钱，每年只赚 1.35%，过去判 PASS。"""
    s = _summary([_split(2017 + i, 0.8, 1.35, is_sharpe=0.9, hold_return=13.0) for i in range(10)])
    assert _verdict(s) == 'WARN'
    assert s['reasons'] == ['样本外年化 1.35%，没有跑赢直接买入持有的 13.01%']
    assert s['beat_ratio'] == 0.0


def test_riding_a_rallying_stock_is_not_an_edge():
    """一直持有的策略，标的自己暴涨就能拿到漂亮的样本外数字，但那不是策略的功劳。"""
    s = _summary([_split(2022 + i, 1.2, 150.0, is_sharpe=0.5, hold_return=220.0) for i in range(4)])
    assert _verdict(s) == 'WARN'


def test_cagr_compounds_instead_of_averaging():
    """+900% 再 -90% 是回到原点；各年平均却有 +405%。"""
    s = _summary([_split(2024, 1.0, 900.0), _split(2025, 1.0, -90.0)])
    assert s['oos_return_mean'] == 405.0 and s['oos_cagr'] == pytest.approx(0.0, abs=0.01)


# ── 股息与买入持有 ──────────────────────────────────────────

def _bars(closes, start='2024-01-01'):
    idx = pd.date_range(start, periods=len(closes), freq='D')
    c = [float(x) for x in closes]
    return pd.DataFrame({'open': c, 'high': c, 'low': c, 'close': c, 'volume': 1}, index=idx)


def test_hold_curve_adds_back_the_ex_dividend_gap():
    curve = _hold_curve(_bars([10, 9.5, 9.5]), {datetime.date(2024, 1, 2): 0.5})
    assert [round(v, 6) for _, v in curve] == [1.0, 1.0, 1.0]      # 跌掉的正好是分红


class _BuyAndSit(bt.Strategy):
    def next(self):
        if not self.position:
            self.buy(size=100)


def test_dividends_are_paid_on_the_ex_date_to_whoever_holds():
    divs = {datetime.date(2024, 1, 1): 9.0, datetime.date(2024, 1, 4): 0.5}      # 首日还没持仓，拿不到
    vals = _run_window(_bars([10] * 6), '2024-01-01', '2024-01-06',
                       _with_dividends(_BuyAndSit, divs), {}, 100_000, 0.0)
    assert vals[-1][1] == pytest.approx(100_000 + 100 * 0.5)


def test_strategy_that_handles_dividends_itself_is_not_paid_twice():
    class Own(_BuyAndSit):
        def _credit_dividend(self, today):
            return 0.0
    assert _with_dividends(Own, {datetime.date(2024, 1, 4): 0.5}) is Own


def test_us_tickers_do_not_hit_the_dividend_source(monkeypatch):
    import crawler.sources.akshare_dividend as ad
    monkeypatch.setattr(ad, 'fetch_dividends', lambda t: pytest.fail('美股不该去取 A 股分红'))
    assert wf._dividends('RGTI') == {}


def test_end_to_end_compares_the_same_period(monkeypatch):
    """买入后一直拿着的策略，样本外收益应与买入持有基本一致，且不能判 PASS。"""
    days = pd.bdate_range('2020-01-01', '2024-12-31')
    df = _bars([10 * 1.0004 ** i for i in range(len(days))])
    df.index = days
    monkeypatch.setattr(wf, 'query_prices', lambda *a, **k: df)
    monkeypatch.setattr(wf, '_dividends', lambda t: {})

    class AllIn(bt.Strategy):
        def next(self):
            if not self.position:
                self.buy()
    r = wf.run_walkforward(AllIn, 'X', grid={}, commission=0.0, start='2020-01-01', end='2024-12-31')
    assert [s['oos_year'] for s in r['splits']] == [2022, 2023, 2024]
    assert r['summary']['oos_cagr'] == pytest.approx(r['summary']['hold_cagr'], abs=0.6)   # 95% 仓位
    assert r['verdict'] != 'PASS'


def test_summary_low_confidence_flag():
    splits = [_split(2024, 1.0, 5.0)]
    assert _summary(splits)['low_confidence'] is True   # < 4 个窗口


# ── default_grid / grid_combos ──────────────────────────────

def _param(arg, default, lo=None, hi=None, wf_sweep=True, type_='float'):
    p = {'arg': arg, 'type': type_, 'default': default, 'label': arg}
    if lo is not None:
        p['min'] = lo
    if hi is not None:
        p['max'] = hi
    if not wf_sweep:
        p['wf_sweep'] = False
    return p


def test_default_grid_sweeps_bounded_params():
    schema = [_param('a', 0.08, 0.03, 0.15), _param('b', 10, 1, 20, type_='int')]
    g = default_grid(schema)
    assert g['a'] == [0.03, 0.08, 0.15]
    assert g['b'] == [1, 10, 20]


def test_default_grid_excludes_wf_sweep_false():
    # 有界但 wf_sweep=False 的资金配置量参数必须固定为 default，不参与扫描
    schema = [_param('grid_step', 0.08, 0.03, 0.15),
              _param('max_tranches', 10, 1, 20, wf_sweep=False, type_='int'),
              _param('lot_cash', 10000, 1000, 100000, wf_sweep=False)]
    g = default_grid(schema)
    assert g['grid_step'] == [0.03, 0.08, 0.15]
    assert g['max_tranches'] == [10]
    assert g['lot_cash'] == [10000.0]
    assert len(grid_combos(g)) == 3


def test_default_grid_unbounded_fixed_to_default():
    schema = [_param('a', 0.08, 0.03, 0.15), _param('c', 42)]
    g = default_grid(schema)
    assert g['c'] == [42.0]


def test_grid_combos_cartesian_and_limit():
    assert len(grid_combos({'a': [1, 2], 'b': [3, 4, 5]})) == 6
    with pytest.raises(ValueError):
        grid_combos({'a': list(range(MAX_GRID_COMBOS + 1))})
