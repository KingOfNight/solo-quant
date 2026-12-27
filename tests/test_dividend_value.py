"""股息估值择仓纯逻辑（strategies/dividend_value.py）单元测试。无需 DB / 网络。

重点覆盖两类：
  1. TTM 分红的**自然日窗口**——按交易日算会把相邻两年分红重复计入（回归测试）
  2. 信号缺失时的降级路径——必须回落底仓，绝不能当作"极贵"或"满仓"
"""
import os
import sys
from datetime import date

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                'em-backtrader'))

from strategies.dividend_value import (  # noqa: E402
    LOT_SIZE, dividend_yield, percentile_rank, rebalance_shares, should_rebalance,
    target_weight, ttm_dividend, vol_scaler,
)


# ── TTM 分红：自然日窗口 ────────────────────────────────────

def test_ttm_dividend_sums_last_12_months():
    ex = [date(2025, 7, 11), date(2026, 1, 16), date(2026, 7, 10)]
    amt = [2.000, 1.013, 1.003]
    # 招行改为半年分红后，TTM 应为最近两笔之和
    assert ttm_dividend(ex, amt, date(2026, 8, 3)) == pytest.approx(2.016)


def test_ttm_dividend_excludes_prior_year_regression():
    """回归：除权日逐年后移时，252 交易日窗口会重复计入两年分红。

    招行 2020-07-10 与 2021-07-13 相隔 368 自然日 ≈ 251 交易日。按交易日窗口
    会把两笔都算进去（1.200+1.253=2.453），股息率虚高近一倍，把 2021 年那个
    「贵」的买点误判成「便宜」——方向刚好反了。按自然日则只留后一笔。
    """
    ex = [date(2020, 7, 10), date(2021, 7, 13)]
    amt = [1.200, 1.253]
    # 2021-07-13 当日：只留本年这笔。上一年那笔已隔 368 天，出窗。
    assert ttm_dividend(ex, amt, date(2021, 7, 13)) == pytest.approx(1.253)
    # 若误按 252 交易日算，此处会得到 2.453（两年之和）——股息率随之虚高一倍
    assert ttm_dividend(ex, amt, date(2021, 7, 13)) != pytest.approx(2.453)


def test_ttm_dividend_counts_from_ex_date_inclusive():
    """除权日当天即计入（当日起该分红已落地），前一日不计。"""
    ex, amt = [date(2021, 7, 13)], [1.253]
    assert ttm_dividend(ex, amt, date(2021, 7, 13)) == pytest.approx(1.253)
    assert ttm_dividend(ex, amt, date(2021, 7, 12)) == 0.0


def test_ttm_dividend_drops_entry_exactly_365_days_old():
    """恰好 365 天前的那笔**剔除**，不是保留。

    年度分红除权日若逐年稳定，恰好一年前那笔与今年这笔处在同一日历位；
    两笔同时计入就是重复计数——正是本模块要防的那个缺陷。
    """
    ex = [date(2025, 8, 3)]
    assert ttm_dividend(ex, [1.0], date(2026, 8, 2)) == pytest.approx(1.0)   # 364 天，留
    assert ttm_dividend(ex, [1.0], date(2026, 8, 3)) == 0.0                  # 365 天整，剔除


def test_ttm_dividend_rejects_mismatched_lengths():
    with pytest.raises(ValueError):
        ttm_dividend([date(2026, 1, 1)], [1.0, 2.0], date(2026, 8, 1))


# ── 股息率 / 分位 ──────────────────────────────────────────

def test_dividend_yield_basic_and_degenerate():
    assert dividend_yield(2.016, 40.36) == pytest.approx(0.04996, abs=1e-4)
    assert dividend_yield(0.0, 40.0) is None      # 无分红记录 → 不可用
    assert dividend_yield(2.0, 0.0) is None       # 价格非法 → 不可用


def test_percentile_rank_needs_enough_history():
    assert percentile_rank([1.0] * 100, 1.0) is None          # 样本不足 → None
    hist = [i / 1000 for i in range(300)]
    assert percentile_rank(hist, 0.0) == pytest.approx(1 / 300)
    assert percentile_rank(hist, 1.0) == pytest.approx(1.0)


def test_percentile_rank_ignores_none_entries():
    hist = [None] * 50 + [i / 1000 for i in range(300)]
    assert percentile_rank(hist, 0.299) == pytest.approx(300 / 300)


# ── 波动率因子 ─────────────────────────────────────────────

def test_vol_scaler_clamps_to_unit_interval():
    assert vol_scaler(0.20, 0.20) == pytest.approx(1.0)
    assert vol_scaler(0.40, 0.20) == pytest.approx(0.5)       # 波动翻倍 → 半仓
    assert vol_scaler(0.10, 0.20) == pytest.approx(1.0)       # 不加杠杆，上限 1
    assert vol_scaler(None, 0.20) is None


# ── 目标仓位 ───────────────────────────────────────────────

def test_target_weight_spans_core_to_full():
    assert target_weight(0.0, 0.0, core_weight=0.6) == pytest.approx(0.6)
    assert target_weight(1.0, 1.0, core_weight=0.6) == pytest.approx(1.0)
    assert target_weight(0.5, 0.5, core_weight=0.6) == pytest.approx(0.8)


def test_target_weight_falls_back_to_core_when_signals_missing():
    """缺数据时必须回落底仓——当成 0 会误判「极贵」而砍仓，当成 1 会盲目满仓。"""
    assert target_weight(None, None, core_weight=0.6) == pytest.approx(0.6)


def test_target_weight_renormalizes_when_one_signal_missing():
    # 估值缺失时，波动因子应独自决定卫星仓，而不是被 vol_weight 打折
    assert target_weight(None, 1.0, core_weight=0.6, vol_weight=0.5) == pytest.approx(1.0)
    assert target_weight(1.0, None, core_weight=0.6, vol_weight=0.5) == pytest.approx(1.0)
    # vol_weight=0 且只有波动信号 → 权重和为 0，退回底仓而非除零
    assert target_weight(None, 1.0, core_weight=0.6, vol_weight=0.0) == pytest.approx(0.6)


def test_target_weight_rejects_invalid_core():
    with pytest.raises(ValueError):
        target_weight(0.5, 0.5, core_weight=1.5)


# ── 再平衡 ─────────────────────────────────────────────────

def test_should_rebalance_respects_band():
    assert not should_rebalance(0.80, 0.90, band=0.15)     # 带内不动
    assert should_rebalance(0.70, 0.90, band=0.15)


def test_rebalance_shares_rounds_to_lots_and_shrinks_trade():
    # 组合 10 万、股价 40、现无持仓、目标 80% → 理论 2000 股，整手可整除
    assert rebalance_shares(100_000, 40.0, 0, 0.80) == 2000
    # 目标 85% → 2125 股，向下取整到 2100（缩小交易量方向）
    assert rebalance_shares(100_000, 40.0, 0, 0.85) == 2100


def test_rebalance_shares_sell_side_rounds_toward_smaller_trade():
    # 持 2500 股、目标 2000 股 → 卖 500
    assert rebalance_shares(100_000, 40.0, 2500, 0.80) == -500
    # 需卖 550 股时向上取整到 -500（少卖，缩小交易量）
    assert rebalance_shares(100_000, 40.0, 2550, 0.80) == -500


def test_rebalance_shares_never_sells_more_than_held():
    assert rebalance_shares(100_000, 40.0, 300, 0.0) == -300


def test_rebalance_shares_degenerate_inputs():
    assert rebalance_shares(100_000, 0.0, 100, 0.8) == 0
    assert rebalance_shares(0.0, 40.0, 100, 0.8) == 0


def test_lot_size_is_a_share_convention():
    assert LOT_SIZE == 100
