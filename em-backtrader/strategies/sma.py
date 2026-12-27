"""SMA 均线策略（纯逻辑层）。

入场：收盘价 > MA
出场：收盘价 < MA
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from framework import Param

NAME = "SMA均线"

PARAMS = {
    'maperiod': Param(int, default=15, min=5, max=50, label="MA 周期"),
}


def should_enter_long(close_now: float, sma_now: float) -> bool:
    return close_now > sma_now


def should_exit_long(close_now: float, sma_now: float) -> bool:
    return close_now < sma_now
