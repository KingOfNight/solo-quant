"""动量策略（纯逻辑层）。

入场：N 期累计收益 > threshold
出场：N 期累计收益 < -threshold
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from framework import Param

NAME = "动量策略"

PARAMS = {
    'period': Param(int, default=20, min=5, max=60, label="动量周期"),
    'threshold': Param(float, default=0.02, min=0.001, max=0.5, step=0.005, label="动量阈值"),
}


def momentum_return(close_now: float, close_lookback: float) -> float:
    if close_lookback == 0:
        return 0.0
    return (close_now - close_lookback) / close_lookback


def should_enter_long(returns: float, threshold: float) -> bool:
    return returns > threshold


def should_exit_long(returns: float, threshold: float) -> bool:
    return returns < -threshold
