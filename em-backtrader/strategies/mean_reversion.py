"""均值回归策略（纯逻辑层）。

入场：close < Bollinger 下轨 且 RSI < 超卖阈值
出场：close > Bollinger 中轨（SMA） 或 RSI > 退出阈值

适用：低波动、震荡为主的标的（如银行股、公用事业），不适合强趋势品种。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from framework import Param

NAME = "均值回归(BB+RSI)"

PARAMS = {
    'bb_period': Param(int, default=20, min=10, max=40, label="布林带周期"),
    'bb_devfactor': Param(float, default=2.0, min=1.5, max=3.0, step=0.1, label="布林带宽度（σ 倍数）"),
    'rsi_period': Param(int, default=14, min=7, max=21, label="RSI 周期"),
    'rsi_oversold': Param(int, default=30, min=15, max=40, label="RSI 超卖阈值"),
    'rsi_exit': Param(int, default=50, min=45, max=70, label="RSI 退出阈值"),
    'trend_filter': Param(bool, default=False, label="启用长期趋势过滤（MA200 之上才入场）"),
    'trend_period': Param(int, default=200, min=50, max=400, label="趋势 MA 周期"),
}


def should_enter_long(close_now: float, bb_low_now: float, rsi_now: float,
                      rsi_oversold: float, trend_ma_now: float = None,
                      trend_filter: bool = False) -> bool:
    base = close_now < bb_low_now and rsi_now < rsi_oversold
    if not base:
        return False
    if trend_filter and trend_ma_now is not None:
        return close_now > trend_ma_now
    return True


def should_exit_long(close_now: float, bb_mid_now: float, rsi_now: float,
                     rsi_exit: float) -> bool:
    return close_now > bb_mid_now or rsi_now > rsi_exit
