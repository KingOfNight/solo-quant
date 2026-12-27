"""数据正确性对账（crawler/core/data_correctness.py）单元测试。不打网络。

比对逻辑做成纯函数就是为了能测这些边界。重点在**会把"没查成"误当"通过"**
的那几条路径——2026-06-26 的并发串位能潜伏两个多月，正是因为所有检查都只看
库内自身，而排查时我自己也因为时区错位得出过一组完全错误的结论。
"""
import os
import sys

import pandas as pd
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from crawler.core.data_correctness import (  # noqa: E402
    compare_series, format_correctness_alert,
)


def S(d):
    return pd.Series(d, dtype='float64')


# ── 基本比对 ──────────────────────────────────────────────

def test_identical_series_has_no_mismatch():
    s = S({'2026-08-01': 100.0, '2026-08-02': 101.0})
    r = compare_series(s, s)
    assert r['overlap'] == 2 and r['mismatches'] == 0 and r['ratio'] == 0.0


def test_detects_wrong_values():
    db = S({'2026-08-01': 18.08, '2026-08-02': 101.0})
    ref = S({'2026-08-01': 131.68, '2026-08-02': 101.0})   # 真实的 USO 串位案例
    r = compare_series(db, ref)
    assert r['mismatches'] == 1
    assert r['worst'] == '2026-08-01'
    assert r['worst_db'] == pytest.approx(18.08)
    assert r['worst_ref'] == pytest.approx(131.68)


def test_small_deviation_within_tolerance_passes():
    """数据源自身的精度/复权差异通常在 0.1% 量级，不该报警。"""
    db = S({'2026-08-01': 100.05})
    ref = S({'2026-08-01': 100.0})
    assert compare_series(db, ref)['mismatches'] == 0


def test_deviation_just_over_tolerance_is_flagged():
    db = S({'2026-08-01': 101.5})
    ref = S({'2026-08-01': 100.0})
    assert compare_series(db, ref)['mismatches'] == 1


# ── 「查不成」不能算通过 ──────────────────────────────────

def test_empty_intersection_reports_zero_overlap():
    """时区错位会造成时间戳完全对不上。必须返回 overlap=0 让调用方判为
    「无法核对」，而不是 mismatches=0 的「通过」。"""
    db = S({'2026-08-01 09:30:00': 100.0})     # 纽约当地时间（库里的口径）
    ref = S({'2026-08-01 13:30:00': 100.0})    # 同一根 bar 的 UTC 表示
    r = compare_series(db, ref)
    assert r['overlap'] == 0 and r['mismatches'] == 0


@pytest.mark.parametrize('db,ref', [
    (None, S({'a': 1.0})), (S({'a': 1.0}), None), (None, None),
    (S({}), S({'a': 1.0})),
])
def test_missing_inputs_report_zero_overlap(db, ref):
    r = compare_series(db, ref)
    assert r['overlap'] == 0 and r['worst'] is None


def test_partial_overlap_only_compares_common_timestamps():
    db = S({'2026-08-01': 100.0, '2026-08-02': 999.0})
    ref = S({'2026-08-01': 100.0, '2026-08-03': 102.0})
    r = compare_series(db, ref)
    assert r['overlap'] == 1 and r['mismatches'] == 0   # 08-02/08-03 不参与


def test_zero_reference_price_is_skipped_not_divided_by():
    """参考价为 0 会让相对偏差变成 inf/NaN。跳过该点，而不是让它污染统计。"""
    db = S({'2026-08-01': 100.0, '2026-08-02': 50.0})
    ref = S({'2026-08-01': 0.0, '2026-08-02': 50.0})
    r = compare_series(db, ref)
    assert r['mismatches'] == 0


# ── 告警文本 ──────────────────────────────────────────────

def test_no_alert_when_all_ok():
    assert format_correctness_alert([
        dict(ticker='AAPL', interval='1d', status='ok', overlap=20,
             mismatches=0, detail='')]) is None


def test_alert_lists_corrupt_series():
    txt = format_correctness_alert([
        dict(ticker='USO', interval='1d', status='corrupt', overlap=20,
             mismatches=19, detail='最差 2026-07-02：库 378.13 vs 源 103.98')])
    assert txt and 'USO' in txt and '19/20' in txt and '378.13' in txt


def test_unknown_is_reported_not_silently_passed():
    """「未能核对」必须出现在告警里。把查不成当通过，正是这类缺陷长期潜伏的原因。"""
    txt = format_correctness_alert([
        dict(ticker='ARQQ', interval='1d', status='unknown', overlap=0,
             mismatches=0, detail='参考数据不可用')])
    assert txt and '未能核对' in txt and 'ARQQ' in txt


def test_alert_caps_long_unknown_list():
    rows = [dict(ticker=f'T{i}', interval='1d', status='unknown', overlap=0,
                 mismatches=0, detail='') for i in range(12)]
    txt = format_correctness_alert(rows)
    assert '等 12 项' in txt
