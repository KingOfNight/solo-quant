"""YFinanceSource 分时窗口的单元测试。不打网络：假的 Ticker 按实测边界模拟 Yahoo 的拒绝规则。

背景：1m 单次请求超过 8 天会被整个拒绝并返回空。停机超过 8 天后，增量起点停在旧日期、
跨度只增不减，1m 从此每轮都被拒，2026-11-25 起断更近一个月。
"""
import datetime as dt
import os
import sys

import pandas as pd
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from crawler.sources import yfinance_source as ys  # noqa: E402

TODAY = dt.date(2026, 12, 23)


def ago(n):
    return (TODAY - dt.timedelta(days=n)).isoformat()


# ── 切段（纯函数）────────────────────────────────────────

def test_daily_request_passes_through_untouched():
    assert ys.plan_windows('1d', '2006-01-01', '2026-12-23', TODAY) == [('2006-01-01', '2026-12-23')]
    assert ys.plan_windows('1d', None, None, TODAY) == [(None, None)]


@pytest.mark.parametrize('interval', ['1m', '5m', '15m', '30m', '1h'])
def test_routine_increment_is_still_one_request(interval):
    """平时每轮只补一两天，不能因为切段多发请求。"""
    assert ys.plan_windows(interval, ago(1), ago(0), TODAY) == [(ago(1), ago(0))]


def test_long_1m_gap_is_split_without_holes_or_overlap():
    w = ys.plan_windows('1m', ago(28), ago(0), TODAY)
    assert w[0][0] == ago(28) and w[-1][1] == ago(0)
    assert all(prev[1] == nxt[0] for prev, nxt in zip(w, w[1:]))
    spans = [(dt.date.fromisoformat(e) - dt.date.fromisoformat(s)).days for s, e in w]
    assert max(spans) <= 7


@pytest.mark.parametrize('interval,keep', [('1m', 29), ('5m', 59), ('15m', 59), ('30m', 59), ('1h', 729)])
def test_start_is_clamped_to_what_yahoo_still_keeps(interval, keep):
    assert ys.plan_windows(interval, ago(2000), ago(0), TODAY)[0][0] == ago(keep)


def test_fully_expired_range_sends_no_request():
    assert ys.plan_windows('1m', ago(60), ago(40), TODAY) == []


def test_1m_cold_start_covers_everything_still_available():
    """没有历史时 start=None。yfinance 会默认取 1 个月，对 1m 同样越界。"""
    w = ys.plan_windows('1m', None, ago(0), TODAY)
    assert w[0][0] == ago(29) and w[-1][1] == ago(0)
    # 其余粒度沿用 yfinance 的默认起点
    assert ys.plan_windows('5m', None, ago(0), TODAY) == [(None, ago(0))]


# ── 下载 ─────────────────────────────────────────────────

class FakeYahoo:
    """每个自然日给一根 bar。越界的请求返回空 DataFrame——真实的 yfinance 就是这样，不抛异常。"""

    def __init__(self):
        self.requests = []
        self.down_from = None           # 此日期及之后的请求一律失败

    def history(self, start=None, end=None, interval=None, auto_adjust=None):
        self.requests.append((start, end))
        lo = dt.date.fromisoformat(start) if start else TODAY - dt.timedelta(days=30)
        hi = dt.date.fromisoformat(end) if end else TODAY
        rejected = interval == '1m' and ((hi - lo).days > 8 or (TODAY - lo).days > 29)
        if rejected or (self.down_from and lo >= self.down_from):
            return pd.DataFrame()
        idx = pd.DatetimeIndex([pd.Timestamp(lo + dt.timedelta(days=i)) + pd.Timedelta(hours=10)
                                for i in range((hi - lo).days)])
        return pd.DataFrame({c: 1.0 for c in ('Open', 'High', 'Low', 'Close', 'Adj Close', 'Volume')},
                            index=idx)


@pytest.fixture
def yahoo(monkeypatch):
    fake = FakeYahoo()
    monkeypatch.setattr(ys.yf, 'Ticker', lambda ticker: fake)
    monkeypatch.setattr(ys.time, 'sleep', lambda s: None)
    monkeypatch.setattr(ys, '_today_et', lambda: TODAY, raising=False)
    return fake


def days(df):
    return [t[:10] for t in df.index]


def test_1m_recovers_by_itself_after_four_weeks_offline(yahoo):
    df = ys.YFinanceSource().download('SPY', '1m', start=ago(28), end=ago(0))
    assert days(df) == [ago(n) for n in range(28, 0, -1)]      # 一天不缺、不重复、按时间排序


def test_1m_can_start_without_history(yahoo):
    df = ys.YFinanceSource().download('SPY', '1m', start=None, end=ago(0))
    assert days(df)[0] == ago(29) and days(df)[-1] == ago(1)


def test_failed_window_never_leaves_a_hole(yahoo):
    """中途失败只能交出连续的前段：下次从库里最新时间戳续拉，跳着写的洞永远补不上。"""
    yahoo.down_from = TODAY - dt.timedelta(days=14)
    df = ys.YFinanceSource().download('SPY', '1m', start=ago(28), end=ago(0))
    assert days(df) == [ago(n) for n in range(28, 14, -1)]
    assert max(s for s, _ in yahoo.requests) == ago(14)        # 失败之后不再往后请求


def test_total_failure_still_returns_none(yahoo):
    yahoo.down_from = dt.date.min
    assert ys.YFinanceSource().download('SPY', '1m', start=ago(28), end=ago(0)) is None
