"""深跌网格补仓（纯逻辑，回测/实盘共享）。

以"上一笔成交价"为参考价：空仓时参考价跟踪高点；价格每跌 grid_step 补一档、
每涨 grid_step 卖一档，最多持有 max_tranches 档，单档金额约 lot_cash。

深档距（默认 8%）使每次价差远大于交易成本（~0.15%），且低频触发——适合震荡市
围绕底仓低买高抛、摊薄成本。回测（2020 年后）在工行/招行上跑出正 edge、招行还
跑赢买入持有。注意：满仓（子弹打光）后无法再补，会随市一路承接，属正常网格风险。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from framework import Param

NAME = "深跌网格补仓"

PARAMS = {
    # 三个参数都设 min/max → 前端统一渲染为滑杆、可调。是否进 walk-forward 默认网格
    # 由 wf_sweep 单独控制（与 UI 解耦）：
    #   grid_step 是唯一的"边际/edge"参数（决定每次价差是否远大于成本）→ 扫描；
    #   max_tranches / lot_cash 是资金配置量、非 edge → wf_sweep=False，不进扫描，
    #   避免把"1 档=非网格"这类退化配置混进稳健性判定。
    'grid_step':    Param(float, default=0.08, min=0.03, max=0.15, step=0.01, label="网格档距（每涨跌触发）"),
    'max_tranches': Param(int,   default=10,   min=1,    max=20,   step=1,    label="最大档数（子弹）", wf_sweep=False),
    'lot_cash':     Param(float, default=10000, min=1000, max=100000, step=1000, label="单档金额（元）", wf_sweep=False),
}


def next_ref_flat(ref: float, price: float) -> float:
    """空仓时参考价跟踪高点，使"深跌"相对近期高点衡量。"""
    return max(ref, price)


def should_buy(price: float, ref: float, step: float, n_lots: int, max_tranches: int) -> bool:
    """价格跌破 ref*(1-step) 且未满仓 → 补一档。"""
    return price <= ref * (1 - step) and n_lots < max_tranches


def should_sell(price: float, ref: float, step: float, n_lots: int) -> bool:
    """价格涨过 ref*(1+step) 且有持仓 → 卖一档。"""
    return price >= ref * (1 + step) and n_lots > 0


def tranche_shares(lot_cash: float, price: float) -> int:
    """单档买入股数（按金额折算，取整）。"""
    return int(lot_cash / price) if price > 0 else 0


def observe_ref(ref, lots, price: float) -> float:
    """仅观测（不交易）时的参考价推进：首 bar 锚定，空仓跟踪高点，持仓保持不动。"""
    if ref is None:
        return price
    return next_ref_flat(ref, price) if not lots else ref


def step_grid(ref, lots, price: float, step: float, max_tranches: int,
              lot_cash: float, shares_fn=tranche_shares):
    """单根 bar 的网格状态推进——回测与实盘信号共用的唯一状态机。

    输入当前状态 (ref, lots) 与本 bar 价格，返回 (new_ref, new_lots, action)：
      action = ('buy', shares) | ('sell', (entry_price, shares)) | None
    lots 为 [(entry_price, shares), ...]（LIFO），不做原地修改（返回新列表），
    便于重放与测试。shares_fn 可注入股数折算规则（回测取整 / A 股整手）。
    资金是否足够属执行层关注点，由调用方在收到 buy action 后自行把关。
    """
    ref = observe_ref(ref, lots, price)
    if should_buy(price, ref, step, len(lots), max_tranches):
        sh = shares_fn(lot_cash, price)
        if sh > 0:
            return ref * (1 - step), lots + [(price, sh)], ('buy', sh)
    elif should_sell(price, ref, step, len(lots)):
        return ref * (1 + step), lots[:-1], ('sell', lots[-1])
    return ref, lots, None
