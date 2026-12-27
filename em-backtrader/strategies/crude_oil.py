"""双 EMA + RSI 趋势跟随策略（纯逻辑层）。

入场：快线上穿慢线 且 RSI 未超买
出场：快线下穿慢线 且 RSI 未超卖
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from framework import Param

NAME = "双EMA+RSI"

PARAMS = {
    'fast_period': Param(int, default=10, min=5, max=30, label="快线 EMA 周期"),
    'slow_period': Param(int, default=30, min=10, max=60, label="慢线 EMA 周期"),
    'rsi_period': Param(int, default=14, min=7, max=21, label="RSI 周期"),
    'rsi_overbought': Param(int, default=70, min=60, max=80, label="RSI 超买阈值"),
    'rsi_oversold': Param(int, default=30, min=20, max=40, label="RSI 超卖阈值"),
}


def should_enter_long(crossover_now: float, rsi_now: float,
                      rsi_overbought: float) -> bool:
    return crossover_now > 0 and rsi_now < rsi_overbought


def should_exit_long(crossover_now: float, rsi_now: float,
                     rsi_oversold: float) -> bool:
    return crossover_now < 0 and rsi_now > rsi_oversold
