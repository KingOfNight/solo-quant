"""ORB 日内开盘区间突破（带 CNN F&G 情绪过滤）。

约定：
- 数据时间戳为 Asia/Shanghai 本地时间（UTC+8，naïve），策略内部转 America/New_York 判断 RTH。
- 开盘区间：每个 ET 交易日 9:30 ET 起 or_minutes 分钟，仅记录 high/low，不交易。
- 入场：close 突破 OR 上轨做多；close 跌破 OR 下轨做空（allow_short）。
- 情绪过滤（use_fg_filter）：
    多头：F&G[前一日] >= fg_long_threshold
    空头：F&G[前一日] <= fg_short_threshold
- 止损：触及对侧 OR 时平仓（位置反向冲击）。
- EOD 平仓：收盘前 eod_buffer_min 分钟强平。
- 仓位：shares = floor(equity * risk_pct / stop_distance)，受 cap_pct/close 上限。
"""
import datetime
import math
import os
import sys
from typing import Optional, Tuple

from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from framework import Param

NAME = "ORB 日内突破"

PARAMS = {
    'or_minutes': Param(int, default=30, min=15, max=120, label="开盘区间分钟数"),
    'fg_long_threshold': Param(float, default=50.0, min=0.0, max=100.0, step=5.0,
                                label="做多 F&G 下限"),
    'fg_short_threshold': Param(float, default=30.0, min=0.0, max=100.0, step=5.0,
                                 label="做空 F&G 上限"),
    'use_fg_filter': Param(bool, default=True, label="启用 F&G 过滤"),
    'allow_short': Param(bool, default=False, label="允许做空"),
    'eod_buffer_min': Param(int, default=5, min=0, max=30, label="收盘前 N 分钟平仓"),
    'risk_pct': Param(float, default=0.01, min=0.002, max=0.05, step=0.002,
                       label="单笔风险比例"),
}

ET = ZoneInfo('America/New_York')
BJ = ZoneInfo('Asia/Shanghai')

MARKET_OPEN_ET = datetime.time(9, 30)
MARKET_CLOSE_ET = datetime.time(16, 0)


def to_et(naive_bj_dt: datetime.datetime) -> datetime.datetime:
    return naive_bj_dt.replace(tzinfo=BJ).astimezone(ET)


def or_window(or_minutes: int) -> Tuple[datetime.time, datetime.time]:
    end_min = MARKET_OPEN_ET.hour * 60 + MARKET_OPEN_ET.minute + or_minutes
    end_h, end_m = divmod(end_min, 60)
    return MARKET_OPEN_ET, datetime.time(end_h, end_m)


def is_in_opening_range(t_et: datetime.time, or_minutes: int) -> bool:
    start, end = or_window(or_minutes)
    return start <= t_et < end


def is_after_or(t_et: datetime.time, or_minutes: int) -> bool:
    _, end = or_window(or_minutes)
    return end <= t_et < MARKET_CLOSE_ET


def eod_cutoff(buffer_min: int) -> datetime.time:
    close_min = MARKET_CLOSE_ET.hour * 60 + MARKET_CLOSE_ET.minute - buffer_min
    h, m = divmod(close_min, 60)
    return datetime.time(h, m)


def is_eod(t_et: datetime.time, buffer_min: int) -> bool:
    return t_et >= eod_cutoff(buffer_min)


def passes_long_filter(fg: Optional[float], threshold: float, use_filter: bool) -> bool:
    if not use_filter:
        return True
    return fg is not None and fg >= threshold


def passes_short_filter(fg: Optional[float], threshold: float, use_filter: bool) -> bool:
    if not use_filter:
        return True
    return fg is not None and fg <= threshold


def position_size_for_stop(equity: float, stop_distance: float, close: float,
                            risk_pct: float, cap_pct: float = 0.95) -> int:
    if equity <= 0 or stop_distance <= 0 or close <= 0:
        return 0
    by_risk = math.floor(equity * risk_pct / stop_distance)
    by_cap = math.floor(equity * cap_pct / close)
    return max(0, min(by_risk, by_cap))
