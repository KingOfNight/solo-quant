"""量子波动突破策略（纯逻辑层，回测与实盘共享）。

⚠️ 已证伪，禁止实盘：anchored walk-forward 判定 FAIL（样本外无 edge，IS 好看
纯属过拟合）。保留本文件仅作回测研究与 WF 验证流程的对照案例；配套的实盘脚本
quantum_live_trader.py / start_trader.sh 已删除。

约定：
- ATR 使用 Wilder（RMA）平滑，与 backtrader 的 ATR 默认一致。
- 入场：收盘价突破布林上轨，且前一根在上轨以下。
- 出场：收盘价跌破布林中轨。
- 仓位：shares = floor(equity * risk_pct / (2 * ATR))，并受 equity * cap_pct / close 上限。
"""
import math
import os
import sys
from typing import Tuple

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from framework import Param

NAME = "量子波动突破"

PARAMS = {
    'bb_period': Param(int, default=20, min=10, max=50, label="布林带周期"),
    'bb_std': Param(float, default=2.0, min=1.0, max=3.0, step=0.1, label="标准差倍数"),
    'atr_period': Param(int, default=14, min=7, max=28, label="ATR 周期"),
    'risk_pct': Param(float, default=0.02, min=0.005, max=0.05, step=0.005, label="单笔风险比例"),
}


def bollinger_bands(closes: pd.Series, period: int, std_factor: float
                    ) -> Tuple[pd.Series, pd.Series, pd.Series]:
    mid = closes.rolling(period).mean()
    sd = closes.rolling(period).std(ddof=0)
    return mid - std_factor * sd, mid, mid + std_factor * sd


def true_range(highs: pd.Series, lows: pd.Series, closes: pd.Series) -> pd.Series:
    prev_close = closes.shift(1)
    return pd.concat([
        highs - lows,
        (highs - prev_close).abs(),
        (lows - prev_close).abs(),
    ], axis=1).max(axis=1)


def wilder_atr(highs: pd.Series, lows: pd.Series, closes: pd.Series,
               period: int) -> pd.Series:
    """Wilder 平滑 ATR：首值用前 period 根 TR 的简单平均，之后用 RMA。"""
    tr = true_range(highs, lows, closes)
    atr = pd.Series(np.nan, index=tr.index)
    if len(tr) < period:
        return atr
    first = tr.iloc[:period].mean()
    atr.iloc[period - 1] = first
    prev = first
    for i in range(period, len(tr)):
        prev = (prev * (period - 1) + tr.iloc[i]) / period
        atr.iloc[i] = prev
    return atr


def should_enter_long(close_now: float, close_prev: float,
                      bb_top_now: float, bb_top_prev: float) -> bool:
    return close_now > bb_top_now and close_prev <= bb_top_prev


def should_exit_long(close_now: float, bb_mid_now: float) -> bool:
    return close_now < bb_mid_now


def position_size(equity: float, atr: float, close: float,
                  risk_pct: float, cap_pct: float = 0.95) -> int:
    if equity <= 0 or atr <= 0 or close <= 0:
        return 0
    by_risk = math.floor(equity * risk_pct / (2.0 * atr))
    by_cap = math.floor(equity * cap_pct / close)
    return max(0, min(by_risk, by_cap))
