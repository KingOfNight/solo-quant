"""均值回归信号（scripts/next_day_signal_bt.py）的持仓状态回归测试。

不读库：用合成价格路径顶掉 query_prices，驱动真实的 MeanReversionStrategy。

锁死的缺陷：离场条件（收盘>中轨 或 RSI>退出线）在多数日子都成立。旧实现只看
指标不看持仓，空仓时也天天推「卖出·建议清仓」——250 个交易日推了 178 天，
模型真正持仓该卖的只有 6 天。卖出只能发生在模型持仓时。
"""
import os
import sys

import pandas as pd
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, 'scripts'))

import next_day_signal_bt as mr  # noqa: E402

CFG = {'ticker': 'TEST.SH', 'name': '测试', 'bb_period': 20, 'bb_devfactor': 2.0,
       'rsi_period': 14, 'rsi_oversold': 30, 'rsi_exit': 50,
       'trend_filter': False, 'trend_period': 200}


def _path() -> pd.DataFrame:
    """震荡 → 急跌（买入）→ 低位徘徊（持有）→ 反弹（卖出）→ 空仓上行。"""
    closes = [10.0 + (0.05 if i % 2 else -0.05) for i in range(60)]
    closes += [9.8, 9.5, 9.2, 8.9, 8.7]
    closes += [8.65, 8.7, 8.68]
    closes += [9.0, 9.4, 9.8, 10.1, 10.3]
    closes += [10.3 + 0.08 * i for i in range(1, 13)]
    idx = pd.bdate_range('2024-01-02', periods=len(closes))
    c = pd.Series(closes, index=idx)
    return pd.DataFrame({'open': c, 'high': c * 1.005, 'low': c * 0.995,
                         'close': c, 'volume': 1e6}, index=idx)


DF = _path()


@pytest.fixture
def upto(monkeypatch):
    """upto(n)：让信号脚本只看到前 n 根 bar，返回 compute_signals 的那一条结果。"""
    monkeypatch.setattr(mr, 'CONFIGS', [CFG])

    def _run(n):
        monkeypatch.setattr(mr, 'query_prices', lambda *a, **k: DF.iloc[:n])
        return mr.compute_signals()
    return _run


def _label(r):
    if r['enter']:
        return '买入'
    if r['exit']:
        return '卖出'
    return '持有' if r['in_pos'] else '观望'


def test_flat_model_never_says_sell_even_when_exit_condition_holds(upto):
    res = upto(len(DF))
    r = res[0]
    snap = r['snapshot']
    # 前提：离场条件确实成立——正是旧实现会报「卖出」的情形
    assert snap['close'] > snap['bb_mid'] and snap['rsi'] > CFG['rsi_exit']
    assert (r['in_pos'], r['enter'], r['exit']) == (False, False, False)
    text = mr.format_telegram(res)
    assert '观望' in text and '距买入' in text
    assert '卖出' not in text and '清仓' not in text


def test_state_follows_the_strategy_buy_hold_sell_flat(upto):
    labels = [_label(upto(n)[0]) for n in range(55, len(DF) + 1)]
    collapsed = [x for i, x in enumerate(labels) if i == 0 or x != labels[i - 1]]
    assert collapsed == ['观望', '买入', '持有', '卖出', '观望']
    assert labels.count('卖出') == 1          # 离场只报一次，之后空仓不再重复


def test_holding_message_shows_entry_and_exit_distance_only(upto):
    labels = [(n, _label(upto(n)[0])) for n in range(55, len(DF) + 1)]
    n_hold = next(n for n, x in labels if x == '持有')
    res = upto(n_hold)
    snap = res[0]['snapshot']
    assert snap['entry_date'] == '2024-04-01'            # 买单次日开盘成交
    assert snap['entry_price'] == pytest.approx(8.7)
    text = mr.format_telegram(res)
    assert '持有' in text and '模型持仓：2024-04-01 建仓 @8.700' in text
    assert '距离场' in text
    assert '距买入' not in text and '清仓' not in text


def test_sell_only_on_the_day_the_held_position_exits(upto):
    labels = [(n, _label(upto(n)[0])) for n in range(55, len(DF) + 1)]
    n_sell = next(n for n, x in labels if x == '卖出')
    res = upto(n_sell)
    assert res[0]['in_pos'] is True
    text = mr.format_telegram(res)
    assert '卖出' in text and '清仓' in text and '模型持仓' in text


def test_buy_day_suggests_lots_and_is_flat(upto):
    labels = [(n, _label(upto(n)[0])) for n in range(55, len(DF) + 1)]
    n_buy = next(n for n, x in labels if x == '买入')
    res = upto(n_buy)
    assert res[0]['in_pos'] is False
    assert '建议买入' in mr.format_telegram(res)
