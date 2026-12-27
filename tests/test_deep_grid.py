"""深跌网格纯逻辑（strategies/deep_grid.py）单元测试。无需 DB / backtrader。

重点覆盖 step_grid——回测与实盘信号共用的唯一状态机：买/卖触发、参考价推移、
LIFO 记账、满仓停买、空仓跟踪高点、股数折算注入。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'em-backtrader'))

from strategies.deep_grid import (  # noqa: E402
    next_ref_flat, observe_ref, should_buy, should_sell, step_grid, tranche_shares,
)

STEP = 0.08
MAXT = 10
LOT = 10000


# ── 基础纯函数 ──────────────────────────────────────────────

def test_next_ref_flat_tracks_high():
    assert next_ref_flat(10.0, 11.0) == 11.0
    assert next_ref_flat(10.0, 9.0) == 10.0


def test_observe_ref():
    assert observe_ref(None, [], 7.5) == 7.5           # 首 bar 锚定
    assert observe_ref(10.0, [], 12.0) == 12.0         # 空仓跟踪高点
    assert observe_ref(10.0, [(9.2, 100)], 12.0) == 10.0  # 持仓时不动


def test_should_buy_sell_thresholds():
    ref = 10.0
    assert should_buy(9.2, ref, STEP, 0, MAXT)          # 恰到 -8%
    assert not should_buy(9.21, ref, STEP, 0, MAXT)     # 差一点不触发
    assert not should_buy(9.2, ref, STEP, MAXT, MAXT)   # 满仓停买
    assert should_sell(10.8, ref, STEP, 1)              # 恰到 +8%
    assert not should_sell(10.79, ref, STEP, 1)
    assert not should_sell(10.8, ref, STEP, 0)          # 空仓无可卖


def test_tranche_shares():
    assert tranche_shares(10000, 7.5) == 1333
    assert tranche_shares(10000, 0) == 0


# ── step_grid 状态机 ────────────────────────────────────────

def test_step_grid_buy_moves_ref_down_and_appends_lot():
    ref, lots, action = step_grid(10.0, [], 9.2, STEP, MAXT, LOT)
    assert action == ('buy', tranche_shares(LOT, 9.2))
    assert lots == [(9.2, tranche_shares(LOT, 9.2))]
    assert abs(ref - 10.0 * (1 - STEP)) < 1e-9


def test_step_grid_sell_pops_lifo_and_moves_ref_up():
    held = [(10.0, 1000), (9.2, 1086)]
    ref, lots, action = step_grid(10.0, held, 10.8, STEP, MAXT, LOT)
    assert action == ('sell', (9.2, 1086))              # LIFO：卖最近一档
    assert lots == [(10.0, 1000)]
    assert abs(ref - 10.0 * (1 + STEP)) < 1e-9
    assert held == [(10.0, 1000), (9.2, 1086)]          # 不原地修改


def test_step_grid_no_action_flat_tracks_high():
    ref, lots, action = step_grid(10.0, [], 11.0, STEP, MAXT, LOT)
    assert action is None and lots == [] and ref == 11.0


def test_step_grid_full_position_no_buy():
    held = [(9.0, 1000)] * MAXT
    ref, lots, action = step_grid(10.0, held, 9.0, STEP, MAXT, LOT)
    assert action is None and len(lots) == MAXT


def test_step_grid_zero_shares_no_buy():
    # 注入整手折算：钱不够一手（100 股）时不下单、参考价不因买入推移
    ref, lots, action = step_grid(10.0, [], 9.2, STEP, MAXT, 500,
                                  shares_fn=lambda cash, px: (int(cash // px) // 100) * 100)
    assert action is None and lots == [] and ref == 10.0


def test_step_grid_replay_round_trip():
    """下跌两档再涨回：买 2 档、LIFO 卖 2 档、清仓后参考价重新跟踪高点。

    触发价按复利推移：买后 ref×0.92，卖出线为 ref×1.08，价格取略破阈值的值。
    10.0 锚定 → 9.19 买(≤9.2) → 8.40 买(≤8.464) → 9.20 卖(≥9.141)
    → 9.90 卖(≥9.872) → 10.9 空仓跟踪高点。
    """
    prices = [10.0, 9.19, 8.40, 9.20, 9.90, 10.9]
    ref, lots = None, []
    actions = []
    for p in prices:
        ref, lots, act = step_grid(ref, lots, p, STEP, MAXT, LOT)
        actions.append(act and act[0])
    assert actions == [None, 'buy', 'buy', 'sell', 'sell', None]
    assert lots == []
    assert ref == 10.9  # 空仓后跟踪到最新高点
