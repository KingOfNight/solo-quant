"""Covered Call 选择逻辑（无 IB 依赖，便于单测）。

输入：标的现价、期权链结构（到期日 + 行权价列表）。
输出：候选到期日、候选行权价。

策略参数（由 runner 注入）：
- target_dte: 目标距到期天数（默认 30）
- target_otm_pct: 目标 OTM 百分比（默认 0.10，即 10% OTM ≈ 25-30Δ for 高 IV 名）
- target_delta: 当 quote 提供 delta 时，从候选 strike 中挑选 |delta| 最接近此值的（默认 0.30）
"""
import datetime
from typing import Iterable, List, Optional


def parse_expiry(s: str) -> datetime.date:
    """IB 到期日格式 YYYYMMDD → date"""
    return datetime.datetime.strptime(s, '%Y%m%d').date()


def is_monthly_expiry(d: datetime.date) -> bool:
    """美股月度期权固定为每月第三个周五。"""
    if d.weekday() != 4:  # Friday
        return False
    return 15 <= d.day <= 21


def pick_expiry(expirations: Iterable[str], target_dte: int = 30,
                today: Optional[datetime.date] = None,
                min_dte: int = 7,
                monthly_only: bool = True) -> Optional[str]:
    """从到期日列表挑选距今 ≈target_dte 的那个，跳过 < min_dte 的近期到期。
    monthly_only=True 时优先月度（第三个周五），strike 颗粒度更细更稳定。"""
    today = today or datetime.date.today()
    candidates = []
    for e in expirations:
        try:
            d = parse_expiry(e)
        except ValueError:
            continue
        dte = (d - today).days
        if dte < min_dte:
            continue
        candidates.append((e, dte, is_monthly_expiry(d)))
    if not candidates:
        return None
    if monthly_only:
        monthly = [(e, dte) for e, dte, m in candidates if m]
        if monthly:
            return min(monthly, key=lambda x: abs(x[1] - target_dte))[0]
    return min(candidates, key=lambda x: abs(x[1] - target_dte))[0]


def pick_strike_by_otm(spot: float, strikes: Iterable[float],
                       target_otm_pct: float = 0.10) -> Optional[float]:
    """选 OTM call 行权价：>= spot 且最接近 spot*(1+target_otm_pct)。"""
    target = spot * (1 + target_otm_pct)
    otm = [s for s in strikes if s > spot]
    if not otm:
        return None
    return min(otm, key=lambda s: abs(s - target))


def candidate_strikes_around(spot: float, strikes: Iterable[float],
                             window_pct: float = 0.20) -> List[float]:
    """返回 spot 附近 [spot, spot*(1+window_pct)] 区间的 OTM strikes，供逐一查 delta 时使用。"""
    lo, hi = spot, spot * (1 + window_pct)
    return sorted([s for s in strikes if lo <= s <= hi])


def pick_strike_by_delta(strike_deltas: List[tuple], target_delta: float = 0.30) -> Optional[float]:
    """从 [(strike, delta), ...] 列表中挑 |delta| 最接近 target_delta 的 strike。"""
    valid = [(s, d) for s, d in strike_deltas if d is not None]
    if not valid:
        return None
    return min(valid, key=lambda x: abs(abs(x[1]) - target_delta))[0]
