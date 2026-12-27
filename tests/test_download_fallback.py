"""scheduler._download_with_fallback 的单元测试：用 fake source 注入工厂。"""
import os
import sys
from unittest.mock import patch

import pandas as pd
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from crawler.core import scheduler


class FakeSource:
    def __init__(self, name, behavior):
        self.name = name
        self.behavior = behavior  # 'ok' / 'empty' / 'raise'

    def download(self, ticker, interval, start, end):
        if self.behavior == 'ok':
            return pd.DataFrame({
                'open': [1.0], 'high': [1.1], 'low': [0.9],
                'close': [1.0], 'adj_close': [1.0], 'volume': [100]
            }, index=pd.Index(['2025-01-01'], name='datetime'))
        if self.behavior == 'empty':
            return pd.DataFrame()
        if self.behavior == 'raise':
            raise ConnectionError(f'{self.name} 未连接')
        return None


def make_factory(mapping):
    """mapping: {'ib': behavior, 'yfinance': behavior}"""
    def factory(name):
        if name in mapping:
            return FakeSource(name, mapping[name])
        raise ValueError(f'未知数据源：{name}')
    return factory


# auto 顺序为先 yfinance 后 ib（2026-06-04 起：yfinance 不依赖 Gateway 在线，作 EOD 主源）

def test_auto_yfinance_success_no_fallback():
    with patch.object(scheduler, 'get_source', make_factory({'ib': 'ok', 'yfinance': 'ok'})):
        df, src = scheduler._download_with_fallback('USO', '1d', None, None, source_name='auto')
    assert df is not None and not df.empty
    assert src == 'yfinance'


def test_auto_yfinance_raises_falls_back_to_ib():
    with patch.object(scheduler, 'get_source', make_factory({'yfinance': 'raise', 'ib': 'ok'})):
        df, src = scheduler._download_with_fallback('USO', '1d', None, None, source_name='auto')
    assert df is not None and not df.empty
    assert src == 'ib'


def test_auto_yfinance_empty_falls_back_to_ib():
    with patch.object(scheduler, 'get_source', make_factory({'yfinance': 'empty', 'ib': 'ok'})):
        df, src = scheduler._download_with_fallback('USO', '1d', None, None, source_name='auto')
    assert src == 'ib'


def test_auto_both_fail_returns_none():
    with patch.object(scheduler, 'get_source', make_factory({'ib': 'raise', 'yfinance': 'empty'})):
        df, src = scheduler._download_with_fallback('USO', '1d', None, None, source_name='auto')
    assert df is None
    assert src is None


def test_ib_only_does_not_fall_back():
    # source=ib 时 IB 失败不应降级到 yfinance
    with patch.object(scheduler, 'get_source', make_factory({'ib': 'raise', 'yfinance': 'ok'})):
        df, src = scheduler._download_with_fallback('USO', '1d', None, None, source_name='ib')
    assert df is None
    assert src is None


def test_yfinance_only_does_not_touch_ib():
    # source=yfinance 时即使 IB 可用也不会尝试
    calls = []

    def factory(name):
        calls.append(name)
        return FakeSource(name, 'ok' if name == 'yfinance' else 'raise')

    with patch.object(scheduler, 'get_source', factory):
        df, src = scheduler._download_with_fallback('USO', '1d', None, None, source_name='yfinance')
    assert src == 'yfinance'
    assert 'ib' not in calls


def test_unknown_source_raises():
    with pytest.raises(ValueError):
        scheduler._download_with_fallback('USO', '1d', None, None, source_name='bogus')
