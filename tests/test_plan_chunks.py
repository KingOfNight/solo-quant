"""纯函数 _plan_chunks 的单元测试。无需真实 TWS 连接。"""
import datetime
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ib_connect.client import IB_INTERVAL_SPEC, _plan_chunks, _parse_duration_days


def test_parse_duration_days():
    assert _parse_duration_days('1 D') == 1
    assert _parse_duration_days('2 W') == 14
    assert _parse_duration_days('1 M') == 30
    assert _parse_duration_days('5 Y') == 365 * 5


def test_single_chunk_covers_range():
    # 5m 上限 2W（14 天），请求仅 5 天 → 单段即可
    chunks = _plan_chunks('5m', start='2025-01-05', end='2025-01-10')
    assert len(chunks) == 1
    end_dt, duration = chunks[0]
    assert duration == '2 W'
    assert end_dt.startswith('20250110')


def test_multi_chunk_5m_over_90_days():
    # 5m 跨 90 天 → chunk=14D，应该切约 7 段
    chunks = _plan_chunks('5m', start='2025-09-01', end='2025-12-01')
    assert 5 <= len(chunks) <= 8
    # 第一段锚在 end
    assert chunks[0][0].startswith('20251201')
    # 每段 duration 都是 '2 W'
    assert all(d == '2 W' for _, d in chunks)


def test_end_none_uses_now():
    # end=None → 第一段 endDateTime 为空串（IB 约定 "now"）
    chunks = _plan_chunks('5m', start='2025-01-01', end=None)
    assert chunks[0][0] == ''


def test_start_none_with_min_history():
    # 1d 有 min_history '2006-01-01'，start=None 应回溯到该日期附近
    chunks = _plan_chunks('1d', start=None, end='2025-12-31')
    total_days = sum(_parse_duration_days(d) for _, d in chunks)
    # 至少应覆盖到 2006-01-01（约 20 年 = 7300 天）
    assert total_days >= 365 * 19
    # 但不应无限延伸 → 最多几段
    assert len(chunks) <= 5


def test_start_none_without_min_history():
    # 5m 没有 min_history_default → 单段
    chunks = _plan_chunks('5m', start=None, end=None)
    assert len(chunks) == 1
    assert chunks[0][0] == ''


def test_chunks_order_new_to_old():
    # 结果顺序应从新到旧
    chunks = _plan_chunks('1h', start='2025-06-01', end='2025-12-01')
    # 第一段锚定 end=2025-12-01
    assert chunks[0][0].startswith('20251201')
    # 每一段 duration 一致
    assert all(d == '1 M' for _, d in chunks)
    # end_str 依次递减
    ends = [c[0] for c in chunks]
    assert ends == sorted(ends, reverse=True)


def test_unknown_interval_raises():
    with pytest.raises(KeyError):
        _plan_chunks('2m', '2025-01-01', '2025-02-01')


def test_ib_interval_spec_aliases():
    from ib_connect.client import BAR_SIZE_MAP, DURATION_MAP
    for k, v in IB_INTERVAL_SPEC.items():
        assert BAR_SIZE_MAP[k] == v[0]
        assert DURATION_MAP[k] == v[1]


def test_1d_covers_20_years_in_reasonable_chunks():
    # 1d 跨 20 年 → chunk 5Y → 4~5 段（最后一段可能略过 start 以保证覆盖）
    chunks = _plan_chunks('1d', start='2005-01-01', end='2025-01-01')
    assert 4 <= len(chunks) <= 5
    assert all(d == '5 Y' for _, d in chunks)
