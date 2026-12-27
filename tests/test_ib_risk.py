"""自动下单风控闸门（ib_connect/risk.py）单元测试。无需 IB / DB / 网络。

这是唯一挡在真实资金前面的一层，故按"能穷举就穷举"来测，重点在边界与
静默失效路径（NaN、负数、大小写、A 股后缀）。
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ib_connect.risk import (  # noqa: E402
    RiskLimits, check_order, is_ib_tradable, limit_price_from, normalize_ticker,
)


def L(**kw) -> RiskLimits:
    base = dict(max_order_value=10_000.0, max_orders_per_day=3)
    base.update(kw)
    return RiskLimits(**base)


# ── 硬约束 ────────────────────────────────────────────────

@pytest.mark.parametrize('t', ['601398.SH', '600036.SH', '000001.SZ', '830799.BJ',
                               '601398.sh'])
def test_a_shares_are_never_ib_tradable(t):
    """A 股不能经 IB 下单——这是约束不是配置，大小写也不能绕过。"""
    assert is_ib_tradable(t) is False
    ok, why = check_order(t, 'BUY', 100, 10.0, 'LMT', L(), 0)
    assert ok is False and 'A 股' in why


@pytest.mark.parametrize('t', ['AAPL', 'SPY', 'GLD', 'gc=f'])
def test_us_tickers_are_tradable(t):
    assert is_ib_tradable(t) is True


def test_empty_ticker_rejected():
    assert is_ib_tradable('') is False
    ok, why = check_order('', 'BUY', 100, 10.0, 'LMT', L(), 0)
    assert ok is False and '为空' in why


@pytest.mark.parametrize('action', ['buy', 'HOLD', '', 'SHORT'])
def test_invalid_action_rejected(action):
    ok, why = check_order('AAPL', action, 10, 100.0, 'LMT', L(), 0)
    assert ok is False and '交易方向' in why


@pytest.mark.parametrize('qty', [0, -5, 1.5, None])
def test_invalid_quantity_rejected(qty):
    ok, why = check_order('AAPL', 'BUY', qty, 100.0, 'LMT', L(), 0)
    assert ok is False and '数量' in why


# ── 闸门 1：白名单 ────────────────────────────────────────

def test_whitelist_blocks_unlisted_ticker():
    ok, why = check_order('TSLA', 'BUY', 10, 100.0, 'LMT', L(whitelist=['AAPL', 'SPY']), 0)
    assert ok is False and '白名单' in why


def test_whitelist_is_case_insensitive():
    ok, _ = check_order('aapl', 'BUY', 10, 100.0, 'LMT', L(whitelist=['AAPL']), 0)
    assert ok is True


def test_empty_whitelist_means_no_restriction():
    """空白名单=不限制。若误当成"全部禁止"，启用后会一笔都下不出去。"""
    ok, _ = check_order('TSLA', 'BUY', 10, 100.0, 'LMT', L(whitelist=[]), 0)
    assert ok is True


# ── 闸门 2：禁用市价单 ────────────────────────────────────

def test_market_order_rejected_by_default():
    ok, why = check_order('AAPL', 'BUY', 10, None, 'MKT', L(), 0)
    assert ok is False and '限价单' in why


def test_market_order_allowed_when_explicitly_enabled():
    ok, _ = check_order('AAPL', 'BUY', 10, None, 'MKT', L(allow_market_order=True), 0)
    assert ok is True


@pytest.mark.parametrize('px', [None, 0.0, -1.0, float('nan'), float('inf')])
def test_limit_order_requires_valid_price(px):
    """NaN/inf 必须显式拦掉：它们会让后面的金额比较静默变成 False，等于绕过金额闸门。"""
    ok, why = check_order('AAPL', 'BUY', 10, px, 'LMT', L(), 0)
    assert ok is False and '限价' in why


# ── 闸门 3：单笔金额上限 ──────────────────────────────────

def test_order_value_at_limit_is_allowed():
    ok, _ = check_order('AAPL', 'BUY', 100, 100.0, 'LMT', L(max_order_value=10_000.0), 0)
    assert ok is True                       # 恰好 10,000 —— 不超过即放行


def test_order_value_above_limit_rejected():
    ok, why = check_order('AAPL', 'BUY', 101, 100.0, 'LMT', L(max_order_value=10_000.0), 0)
    assert ok is False and '单笔金额' in why and '10,100' in why


def test_rejection_reason_names_the_numbers():
    """拒绝原因必须带具体数值，否则线上只能看到"被拒绝"、无从判断是配紧了还是有 bug。"""
    _, why = check_order('AAPL', 'BUY', 500, 100.0, 'LMT', L(max_order_value=1_000.0), 0)
    assert '50,000' in why and '1,000' in why


# ── 闸门 4：每日笔数上限 ──────────────────────────────────

def test_daily_count_below_limit_allowed():
    ok, why = check_order('AAPL', 'BUY', 1, 10.0, 'LMT', L(max_orders_per_day=3), 2)
    assert ok is True and '第 3 笔' in why


def test_daily_count_at_limit_rejected():
    ok, why = check_order('AAPL', 'BUY', 1, 10.0, 'LMT', L(max_orders_per_day=3), 3)
    assert ok is False and '上限 3' in why


# ── 参数校验 ──────────────────────────────────────────────

@pytest.mark.parametrize('kw', [
    dict(max_order_value=0), dict(max_order_value=-1), dict(max_order_value=None),
    dict(max_orders_per_day=0), dict(max_orders_per_day=None),
])
def test_limits_reject_degenerate_config(kw):
    """额度留空/为零等于没有上限，比不开自动更危险，必须在构造时就拒绝。"""
    with pytest.raises(ValueError):
        L(**kw)


# ── 限价推导 ──────────────────────────────────────────────

def test_limit_price_moves_in_the_right_direction():
    assert limit_price_from(100.0, 'BUY', 30) == 100.30      # 买单上浮
    assert limit_price_from(100.0, 'SELL', 30) == 99.70      # 卖单下浮


@pytest.mark.parametrize('px', [None, 0.0, -1.0, float('nan')])
def test_limit_price_returns_none_for_bad_reference(px):
    """参考价非法时返回 None，由 check_order 拦下——绝不退化成市价单。"""
    assert limit_price_from(px, 'BUY') is None


def test_normalize_ticker_trims_and_uppercases():
    assert normalize_ticker('  aapl ') == 'AAPL'
    assert normalize_ticker(None) == ''


# ── 闸门 5：不得意外做空 / 超买 ────────────────────────────

def test_sell_with_zero_holding_is_naked_short_and_rejected():
    """信号来自历史重放，模拟仓位未必等于实际持仓。

    实测过：招行深跌网格在模拟仓位下给出 SELL 330 股。若实际持仓为 0 而照单
    执行，就是裸卖空——纯粹的意外风险敞口，不是任何策略的本意。
    """
    ok, why = check_order('AAPL', 'SELL', 330, 100.0, 'LMT', L(max_order_value=1e9),
                          0, holding_shares=0)
    assert ok is False and '裸卖空' in why


def test_sell_exceeding_holding_is_rejected():
    ok, why = check_order('AAPL', 'SELL', 500, 100.0, 'LMT', L(max_order_value=1e9),
                          0, holding_shares=300)
    assert ok is False and '超过实际持仓 300' in why


def test_sell_within_holding_is_allowed():
    ok, _ = check_order('AAPL', 'SELL', 300, 100.0, 'LMT', L(max_order_value=1e9),
                        0, holding_shares=300)
    assert ok is True


def test_holding_unknown_skips_the_short_check():
    """holding_shares=None 表示"未提供"，此时不做该项判断而非当成 0 —— 
    当成 0 会把所有卖出信号误判为裸空。"""
    ok, _ = check_order('AAPL', 'SELL', 300, 100.0, 'LMT', L(max_order_value=1e9),
                        0, holding_shares=None)
    assert ok is True


def test_buy_exceeding_available_cash_is_rejected():
    ok, why = check_order('AAPL', 'BUY', 100, 100.0, 'LMT', L(max_order_value=1e9),
                          0, available_cash=5_000)
    assert ok is False and '超过可用资金' in why


def test_buy_within_cash_allowed():
    ok, _ = check_order('AAPL', 'BUY', 10, 100.0, 'LMT', L(max_order_value=1e9),
                        0, available_cash=5_000)
    assert ok is True
