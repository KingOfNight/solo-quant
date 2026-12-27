"""固定配比 + 偏离再平衡（纯逻辑，回测/信号共享）。

工行 30%、招行 30%、国债 ETF 20%、黄金 ETF 20%；任一标的偏离目标超过 5 个百分点就全部调回，
平时不动。不预测涨跌，收益来自长期持有与股息，国债和黄金的作用是压回撤。

**为什么放弃择时**（2026-12-23 检验；2014-01 起，次日开盘成交、计费率、股息到账）：

    均值回归 6.5% / -12.5%    深跌网格 5.1% / -8.0%      （年化 / 最大回撤，资金平分工行招行）
    两只各半持有 14.7% / -31.6%    本策略 12.2% / -19.9%，13 年触发 15 次（20 万本金）

- 均值回归 1440 组、网格 24 组参数，事后挑最好的也没有一组赢过买入持有：平均仓位只有 5%~21%；
- 两只之间按强弱轮动在 2014 年后有效，放到 2008~2013 年反而每年少赚 3.6 个点；
- 趋势过滤、多资产 ETF 动量轮动（12 种设定）也都不如直接持有。

本策略对参数不敏感：偏离 4~8 个点、每天或每月检查、本金 5 万~100 万，年化都在 11.7%~12.4%；
同样回撤下比「银行 62% + 现金」每年多 1.6 个点。

**诚实边界**：国债和黄金在这段时间偏顺风，这两只银行也比同行涨得好（15 家银行等权 12.2%），
不能拿历史收益当预期。较可靠的是回撤变小，2014~2018、2019~2022、2023~2026 三段都成立。
"""
import math
from typing import Dict, List, Mapping, Sequence, Tuple

NAME = '固定配比·再平衡'

TARGETS: Dict[str, float] = {
    '601398.SH': 0.30,
    '600036.SH': 0.30,
    '511010.SH': 0.20,
    '518880.SH': 0.20,
}
NAMES = {'601398.SH': '工商银行', '600036.SH': '招商银行',
         '511010.SH': '国债ETF', '518880.SH': '黄金ETF'}

#: 偏离目标超过这么多才调仓
BAND = 0.05
#: 调仓至少要让最大偏离缩小这么多，否则不值得动
MIN_GAIN = 0.01
#: A 股与场内 ETF 的最小交易单位
LOT_SIZE = 100
#: 费率：佣金 + 过户费；卖出另加印花税（ETF 免，这里统一从严）
BUY_COST, SELL_COST = 0.0003, 0.0008


def total_value(shares: Mapping[str, int], cash: float, prices: Mapping[str, float]) -> float:
    return cash + sum(shares.get(t, 0) * prices[t] for t in TARGETS)


def weights(shares: Mapping[str, int], cash: float, prices: Mapping[str, float]) -> Dict[str, float]:
    total = total_value(shares, cash, prices)
    return {t: shares.get(t, 0) * prices[t] / total if total > 0 else 0.0 for t in TARGETS}


def max_drift(shares: Mapping[str, int], cash: float, prices: Mapping[str, float]) -> float:
    """偏离目标最多的那个标的偏了多少（绝对值）。"""
    w = weights(shares, cash, prices)
    return max(abs(w[t] - TARGETS[t]) for t in TARGETS)


def plan(shares: Mapping[str, int], cash: float, prices: Mapping[str, float]) -> Dict[str, int]:
    """调回目标的交易 {标的: 股数变化}，整手，只含非零项。卖出所得可用于买入。"""
    total = total_value(shares, cash, prices)
    if total <= 0:
        return {}
    lot = {t: prices[t] * LOT_SIZE / total for t in TARGETS}          # 一手占总资产的比例
    # 对「差多少手」取整，而不是对目标股数取整：持股可能有送股留下的零头，而交易必须是整手
    delta = {t: max(math.floor(TARGETS[t] / lot[t] - shares.get(t, 0) / LOT_SIZE + 0.5),
                    -(shares.get(t, 0) // LOT_SIZE)) * LOT_SIZE for t in TARGETS}
    # 四舍五入到整手后现金可能不够：逐手减买单，每次减「减完离目标最近」的那个。
    # 不能减超配最多的：一手国债 ETF 约 1.4 万元，20 万本金时减一手就从 21% 掉到 14%。
    while apply(shares, cash, prices, delta)[1] < 0:
        buys = [t for t, d in delta.items() if d > 0]
        if not buys:
            break
        cut = min(buys, key=lambda t: abs((shares.get(t, 0) + delta[t]) / LOT_SIZE * lot[t]
                                          - lot[t] - TARGETS[t]))
        delta[cut] -= LOT_SIZE
    return {t: d for t, d in delta.items() if d}


def rebalance(shares: Mapping[str, int], cash: float, prices: Mapping[str, float],
              band: float = BAND) -> Dict[str, int]:
    """需要调仓时返回交易清单，否则返回空。

    偏离超过 band 还不够，调完必须明显更接近目标：本金 10 万时国债 ETF 买 1 手是 14%、
    2 手是 28%，怎么凑都差 5 个点以上，只看偏离会天天触发（实测 13 年 176 次）。
    """
    before = max_drift(shares, cash, prices)
    if before <= band:
        return {}
    trades = plan(shares, cash, prices)
    after = max_drift(*apply(shares, cash, prices, trades), prices)
    return trades if before - after >= MIN_GAIN else {}


def apply(shares: Mapping[str, int], cash: float, prices: Mapping[str, float],
          trades: Mapping[str, int]) -> Tuple[Dict[str, int], float]:
    """按给定价格执行交易，返回 (新持股, 新现金)。"""
    new = {t: shares.get(t, 0) + trades.get(t, 0) for t in TARGETS}
    for t, d in trades.items():
        cash -= d * prices[t] * (1 + BUY_COST if d > 0 else 1 - SELL_COST)
    return new, cash


def simulate(days: Sequence, opens: Mapping[str, Sequence[float]], closes: Mapping[str, Sequence[float]],
             dividends: Mapping[str, Sequence[float]], capital: float = 200_000.0,
             cash_rate: float = 0.02, band: float = BAND) -> Tuple[List[float], List]:
    """逐日回放：收盘判断、次日开盘成交、除权日到账、闲置现金按 cash_rate 计息。

    返回 (每日净值, 触发调仓的日期)。首日开盘建仓，不计入触发。
    """
    shares: Dict[str, int] = {t: 0 for t in TARGETS}
    cash, act, navs, triggers = float(capital), True, [], []
    for i, day in enumerate(days):
        if i:
            cash *= 1 + cash_rate * (day - days[i - 1]).days / 365
            cash += sum(shares[t] * dividends[t][i] for t in TARGETS)
        if act:
            px = {t: opens[t][i] for t in TARGETS}
            shares, cash = apply(shares, cash, px, plan(shares, cash, px))
        px = {t: closes[t][i] for t in TARGETS}
        navs.append(total_value(shares, cash, px))
        act = bool(rebalance(shares, cash, px, band))
        if act:
            triggers.append(day)
    return navs, triggers
