"""分钟级采集节流（scheduler._intraday_due）单元测试。不打网络、不碰库。

此前每 5 分钟无差别重拉全部 5 种粒度：交易时段 78 轮 × 5 粒度 × 20 标的 =
7800 次请求/日，而 1h 线一天只产生 7 根 bar。按各粒度自身周期拉可降到 4040 次。
"""
import datetime
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from crawler.core import scheduler as sc  # noqa: E402

T0 = datetime.datetime(2026, 8, 7, 10, 0, 0)


@pytest.fixture(autouse=True)
def clean_state():
    sc._last_intraday_run.clear()
    yield
    sc._last_intraday_run.clear()


def test_all_due_on_first_run():
    """进程启动后首轮全部要拉——重启往往意味着刚补过洞或改过配置。"""
    assert all(sc._intraday_due(i, T0) for i in sc.INTRADAY_INTERVALS)


@pytest.mark.parametrize('elapsed,expected', [
    (5, ['1m', '5m']),
    (15, ['1m', '5m', '15m']),
    (30, ['1m', '5m', '15m', '30m']),
    (60, ['1m', '5m', '15m', '30m', '1h']),
])
def test_due_by_own_period(elapsed, expected):
    for i in sc.INTRADAY_INTERVALS:
        sc._last_intraday_run[i] = T0
    t = T0 + datetime.timedelta(minutes=elapsed)
    assert [i for i in sc.INTRADAY_INTERVALS if sc._intraday_due(i, t)] == expected


def test_tick_jitter_does_not_postpone_a_whole_period():
    """调度器 tick 有秒级抖动。严格 >= period 会让 15m 每次都差几秒而顺延，
    实际变成 30 分钟拉一次——容差就是为了防这个。"""
    sc._last_intraday_run['15m'] = T0
    almost = T0 + datetime.timedelta(minutes=14, seconds=58)
    assert sc._intraday_due('15m', almost) is True


def test_not_due_before_period():
    sc._last_intraday_run['30m'] = T0
    assert sc._intraday_due('30m', T0 + datetime.timedelta(minutes=20)) is False


def test_unknown_interval_always_due():
    """未登记的粒度按"要拉"处理——宁可多拉，也不要静默漏采。"""
    assert sc._intraday_due('4h', T0) is True


def test_daily_request_volume_is_roughly_halved():
    """交易时段 6.5 小时、每 5 分钟一 tick，统计各粒度实际触发次数。"""
    for i in sc.INTRADAY_INTERVALS:
        sc._last_intraday_run[i] = T0
    fired = {i: 0 for i in sc.INTRADAY_INTERVALS}
    for k in range(1, 79):                      # 78 个 tick
        t = T0 + datetime.timedelta(minutes=5 * k)
        for i in sc.INTRADAY_INTERVALS:
            if sc._intraday_due(i, t):
                fired[i] += 1
                sc._last_intraday_run[i] = t
    total = sum(fired.values())
    assert fired['1m'] == fired['5m'] == 78      # 最细粒度仍每轮拉
    assert fired['1h'] <= 7                      # 1h 线一天仅 7 根 bar
    assert total < 78 * len(sc.INTRADAY_INTERVALS) * 0.6
