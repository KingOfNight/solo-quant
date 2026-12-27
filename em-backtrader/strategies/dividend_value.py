"""股息估值择仓（纯逻辑，回测/实盘共享）。

**为工行/招行这类高股息银行股定制**，与既有两个策略的根本区别：

1. **底仓永不清零**。实测 2018-01 至今股息占总收益：招行 62%（不复权 +36.3%
   vs 总收益 +96.1%）、工行 72%（+28.8% vs +102.4%）。旧的均值回归策略长期
   把仓位压在 15~20%，等于系统性丢掉大部分收益。
2. **不赌价格方向**。实测两票日收益自相关在 1/5/10/20 日全部 ≈0，既无动量也无
   均值回归 edge——旧的两个策略赌的统计性质根本不存在。本策略按**波动率**
   （相对自身历史中位）调节卫星仓，股息率分位作为可选的降回撤项。
3. **宽再平衡带**。A 股无法经 IB 下单，只能人工执行，故以低换手为硬约束。

股息在本策略里的角色是**结构性的而非战术性的**：它决定了「必须始终持有底仓」
这个设计（不持有就拿不到占总收益 6~7 成的股息），而不是「何时加减仓」的信号——
后者实测无效，见 vol_weight 的说明。

实测年化 / 最大回撤（backtrader 全摩擦口径：次日开盘成交、0.1% 佣金、100 股
整手、股息按到账日再投；数据截至 2026-07-27）：

                  近 5 年（2021-08~）        近 10 年（2016-08~）    调仓次数
    工行  买入持有   +17.01% / -15.2%       +11.40% / -34.4%
          本策略     +15.75% / -13.9%       +10.92% / -32.2%       9 / 15
    招行  买入持有    +0.94% / -49.1%       +12.92% / -50.8%
          本策略      +0.75% / -46.2%       +12.38% / -47.2%       7 / 9

**四个窗口全部小幅跑输买入持有**：本策略用 0.2~1.3pp 的年收益，换 1.2~3.6pp 的
回撤。它是风险调节器，不是收益增强器——早先在理想化模型里测出的"工行 10 年
跑赢基准"，在计入真实交易摩擦后不成立。若你不在意回撤，买入持有更划算。

诚实边界：仓位管理（只做多、不加杠杆）只能对标的收益做 0~1 的缩放，
**不能凭空创造收益**。招行 2021-08~2026-07 买入持有年化仅 +0.94%，该窗口内
本策略也只有 +0.75%。它改善的是回撤与买点纪律，不是把石头变金子。

⚠️ 数据陷阱：**不要用 akshare/EastMoney 的 adjust='hfq' 算收益率**。实测其后复权
序列与不复权序列互不自洽——招行 2024-08-05~2025-07-10 无任何分红，不复权涨
+50.3%，后复权却只有 +36.8%，复权因子在无公司行为时从 5.3464 漂到 4.8659。
正确做法是自建：TR_t = TR_{t-1} × (P_t × 送转比 + D_t) / P_{t-1}，
可用"无分红区间应与不复权完全相等"验算。
"""
import os
import sys
from datetime import date, timedelta
from typing import Optional, Sequence

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from framework import Param

# 默认只用波动信号，故名称不写"估值"——估值分位是可选降回撤项（vol_weight<1）
NAME = "股息底仓·波动择仓"

PARAMS = {
    # core 是"永不卖出的底仓"，决定策略下限；实测 0.4~0.7 区间 CAGR 差异 <1.4pp，
    # 不是敏感参数，故不进 walk-forward 扫描（它是风险偏好，不是 edge）。
    'core_weight':   Param(float, default=0.60, min=0.2, max=1.0, step=0.05,
                           label="底仓比例（永不卖出）", wf_sweep=False),
    'dy_window_days': Param(int, default=756, min=252, max=1260, step=126,
                            label="股息率分位回看窗口（交易日）"),
    # 默认 1.0 = 只用波动信号。估值（股息率分位）实测在工行上**单调有害**
    # （vol_weight 0→1 对应年化 8.79%→12.10%，10 年窗口），在招行上则是噪声
    # （2.39/1.76/1.75/2.67/1.96，无规律）；去趋势后 IC 也只有 0.036~0.159。
    # 但它确实能压回撤（工行 10 年：纯估值 -23.4% vs 纯波动 -31.3%），
    # 故保留为可调项——想要更低回撤、愿意让出收益时下调此值。
    'vol_weight':    Param(float, default=1.0, min=0.0, max=1.0, step=0.1,
                           label="波动率信号占卫星仓权重（其余归股息估值）"),
    # 宽带是刻意的：实测 ±2%~±30% 的 CAGR 落在 10.5~11.1%，对带宽不敏感，
    # 那就取换手最低的一侧。±2% 年换手 38%，±20% 只有 6%。
    'rebalance_band': Param(float, default=0.15, min=0.02, max=0.40, step=0.01,
                            label="再平衡带（偏离超过才调仓）", wf_sweep=False),
}

#: A 股最小交易单位（1 手 = 100 股）
LOT_SIZE = 100


def ttm_dividend(ex_dates: Sequence[date], amounts: Sequence[float],
                 as_of: date) -> float:
    """截至 as_of 的最近 12 个月每股分红合计。

    **必须按自然日 365 天算，不能按 252 个交易日。** 招行年度除权日逐年后移
    （2020-07-10 → 2021-07-13，相隔 368 自然日 ≈ 251 交易日），252 交易日窗口
    会把相邻两年的分红同时计入，使股息率虚高近一倍——2021 年真实股息率 2.69%
    会被算成 4.91%，把"贵"误判成"便宜"，方向刚好反了。
    """
    if len(ex_dates) != len(amounts):
        raise ValueError('ex_dates 与 amounts 长度不一致')
    floor = as_of - timedelta(days=365)
    return float(sum(a for d, a in zip(ex_dates, amounts) if floor < d <= as_of))


def dividend_yield(ttm_div: float, price: float) -> Optional[float]:
    """TTM 股息率。价格非正或无分红记录时返回 None（不可用，而非 0）。"""
    if price <= 0 or ttm_div <= 0:
        return None
    return ttm_div / price


def percentile_rank(history: Sequence[float], current: float) -> Optional[float]:
    """current 在 history 中的分位（0~1）。history 只应包含**当日之前**的值。

    返回 None 表示样本不足——调用方须回落到底仓，而不是当作 0 或 0.5，
    否则新上市/数据缺失会被误读成"极贵"。
    """
    vals = [v for v in history if v is not None]
    if len(vals) < 252:
        return None
    return sum(1 for v in vals if v <= current) / len(vals)


def vol_scaler(vol_now: float, vol_reference: float) -> Optional[float]:
    """波动率缩放因子，∈[0,1]：当前波动高于自身历史中位则减仓。

    参考值取**自身历史中位数**（扩展窗口）而非外部常数，使其没有可调空间——
    波动聚集是金融里最稳健的经验事实之一，这里靠的是先验，不是在本标的上拟合。
    """
    if vol_now is None or vol_reference is None or vol_now <= 0:
        return None
    return min(1.0, max(0.0, vol_reference / vol_now))


def target_weight(dy_rank: Optional[float], vol_scale: Optional[float],
                  core_weight: float = 0.60,
                  vol_weight: float = PARAMS['vol_weight'].default) -> float:
    """目标仓位 ∈ [core_weight, 1.0]。

    卫星仓 = 估值分位与波动因子的加权混合；任一信号缺失则该信号不参与
    （权重重新归一），两者都缺失时退回底仓——缺数据时保守，绝不满仓。
    """
    if not 0.0 <= core_weight <= 1.0:
        raise ValueError(f'core_weight 须在 0~1，收到 {core_weight}')
    parts, weights = [], []
    if dy_rank is not None:
        parts.append(dy_rank)
        weights.append(1.0 - vol_weight)
    if vol_scale is not None:
        parts.append(vol_scale)
        weights.append(vol_weight)
    total = sum(weights)
    if not parts or total <= 0:
        return core_weight
    satellite = sum(p * w for p, w in zip(parts, weights)) / total
    return core_weight + (1.0 - core_weight) * satellite


def should_rebalance(current_weight: float, target: float, band: float = 0.15) -> bool:
    """仅当实际仓位偏离目标超过 band 才调仓——人工执行，越少动越好。"""
    return abs(current_weight - target) > band


def rebalance_shares(portfolio_value: float, price: float,
                     current_shares: int, target_weight_: float) -> int:
    """调仓股数（正=买入，负=卖出），已按 100 股整手取整。

    买入向下取整、卖出向上取整（均为**缩小交易量**方向），避免超出目标仓位；
    卖出不会超过现有持仓。
    """
    if price <= 0 or portfolio_value <= 0:
        return 0
    target_shares = portfolio_value * target_weight_ / price
    delta = target_shares - current_shares
    lots = int(delta / LOT_SIZE) if delta > 0 else -int(-delta / LOT_SIZE)
    shares = lots * LOT_SIZE
    if shares < 0:
        shares = max(shares, -current_shares)
    return shares
