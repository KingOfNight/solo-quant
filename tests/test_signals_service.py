"""运行中信号服务（server/services/signals.py）单元测试。

全部打桩，不打网络也不读库——这里要验的是**编排与降级**，不是各信号脚本
自身的算法（那些在各自的测试里覆盖）。

重点：单个策略计算失败必须只影响它自己。若一个异常能掀翻整页，某天某个脚本
出问题就会让整个「运行中」页面白掉，而使用者根本不知道另外两个策略是好的。
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from server.services import signals as sv  # noqa: E402


def _ok_strategy(key='alpha', date='2026-08-04', notify_key='notify.deep_grid'):
    return {
        'key': key, 'name': f'策略{key}', 'kind': sv._KIND_TIMING,
        'notify_key': notify_key, 'headline': '信号',
        'items': [{'ticker': '600036.SH', 'name': '招商银行', 'ok': True,
                   'date': date, 'price': 39.0, 'action': 'watch',
                   'action_label': '观望', 'detail': [], 'suggestion': None}],
    }


@pytest.fixture
def no_calendar(monkeypatch):
    """交易日历固定为 2026-08-04，避免测试打网络、也不随真实日期漂移。"""
    monkeypatch.setattr(sv, '_last_trading_day', lambda today: '2026-08-04')
    monkeypatch.setattr(sv, '_scripts_on_path', lambda: None)
    monkeypatch.setattr(sv, 'notify_enabled', lambda key: True)


def test_marks_stale_when_signal_date_behind_trading_day(no_calendar, monkeypatch):
    monkeypatch.setattr(sv, '_BUILDERS', (lambda: _ok_strategy(date='2026-07-27'),))
    s = sv.live_signals()['strategies'][0]
    assert s['signal_date'] == '2026-07-27'
    assert s['stale'] is True


def test_not_stale_when_up_to_date(no_calendar, monkeypatch):
    monkeypatch.setattr(sv, '_BUILDERS', (lambda: _ok_strategy(date='2026-08-04'),))
    assert sv.live_signals()['strategies'][0]['stale'] is False


def test_no_items_is_not_reported_as_stale(no_calendar, monkeypatch):
    """一条标的都没有时不该谎称"过期"——那是"无数据"，两种问题排查方向不同。"""
    empty = dict(_ok_strategy(), items=[])
    monkeypatch.setattr(sv, '_BUILDERS', (lambda: empty,))
    s = sv.live_signals()['strategies'][0]
    assert s['stale'] is False
    assert s['signal_date'] is None


def test_one_failing_strategy_does_not_break_the_others(no_calendar, monkeypatch):
    def _boom():
        raise RuntimeError('数据源炸了')

    monkeypatch.setattr(sv, '_BUILDERS', (_boom, lambda: _ok_strategy(key='beta')))
    out = sv.live_signals()['strategies']
    assert len(out) == 2
    assert 'error' in out[0] and '数据源炸了' in out[0]['error']
    assert out[1]['name'] == '策略beta' and 'error' not in out[1]


def test_stale_uses_latest_date_across_items(no_calendar, monkeypatch):
    """多标的时按最新的那条判断，否则一只票缺数据就会把整条策略标成过期。"""
    s = _ok_strategy(date='2026-07-27')
    s['items'].append({'ticker': '601398.SH', 'name': '工商银行', 'ok': True,
                       'date': '2026-08-04', 'price': 7.7, 'action': 'watch',
                       'action_label': '观望', 'detail': [], 'suggestion': None})
    monkeypatch.setattr(sv, '_BUILDERS', (lambda: s,))
    assert sv.live_signals()['strategies'][0]['stale'] is False


def test_failed_items_excluded_from_date_calculation(no_calendar, monkeypatch):
    s = _ok_strategy(date='2026-08-04')
    s['items'].append({'ticker': 'X', 'name': 'X', 'ok': False, 'reason': '无数据'})
    monkeypatch.setattr(sv, '_BUILDERS', (lambda: s,))
    out = sv.live_signals()['strategies'][0]
    assert out['signal_date'] == '2026-08-04'
    assert out['stale'] is False


# ── 均值回归：持仓状态映射 ────────────────────────────────

def _mr_row(in_pos, enter=False, exit_=False):
    return {'cfg': {'ticker': '600036.SH', 'name': '招商银行', 'trend_period': 200},
            'enter': enter, 'exit': exit_, 'in_pos': in_pos,
            'snapshot': {'date': '2026-11-06', 'close': 42.88, 'bb_low': 41.88,
                         'bb_mid': 42.64, 'rsi': 55.9, 'trend_ma': None,
                         'entry_date': '2026-10-28' if in_pos else None,
                         'entry_price': 41.5 if in_pos else None}}


@pytest.mark.parametrize('row, action, label, held', [
    (_mr_row(False), 'watch', '观望', '空仓'),
    (_mr_row(True), 'hold', '持有', '2026-10-28 建仓 @41.500'),
    (_mr_row(True, exit_=True), 'sell', '卖出', '2026-10-28 建仓 @41.500'),
    (_mr_row(False, enter=True), 'buy', '买入', '空仓'),
])
def test_mean_reversion_reports_model_position(monkeypatch, row, action, label, held):
    """「卖出」只在模型持仓时出现；持仓未离场是「持有」，不能与空仓的「观望」混同。"""
    from crawler.core.signal_tasks import _scripts_on_path
    _scripts_on_path()
    import next_day_signal_bt
    monkeypatch.setattr(next_day_signal_bt, 'compute_signals', lambda: [row])
    item = sv._mean_reversion()['items'][0]
    assert (item['action'], item['action_label']) == (action, label)
    assert {'label': '模型持仓', 'value': held} in item['detail']


# ── 固定配比 ──────────────────────────────────────────────

def _alloc(monkeypatch, **kw):
    from crawler.core.signal_tasks import _scripts_on_path
    _scripts_on_path()
    import allocation_signal as a
    even = dict.fromkeys(a.TARGETS, 0.25)
    r = dict(ok=True, date='2026-12-23', prices=dict.fromkeys(a.TARGETS, 10.0), weights=even,
             shares=dict.fromkeys(a.TARGETS, 1000), trades={}, first=False, total=40_000.0)
    monkeypatch.setattr(a, 'compute', lambda: {**r, **kw})
    return sv._allocation()


def test_allocation_shows_weights_and_stays_quiet_when_balanced(monkeypatch):
    s = _alloc(monkeypatch)
    assert {i['action'] for i in s['items']} == {'hold'}
    assert s['items'][0]['action_label'] == '25.0%' and s['items'][0]['suggestion'] == '不用动'
    assert {'label': '偏离', 'value': '-5.0 点'} in s['items'][0]['detail']


def test_allocation_lists_the_trades_when_action_is_needed(monkeypatch):
    s = _alloc(monkeypatch, trades={'601398.SH': 200, '518880.SH': -300})
    by = {i['ticker']: i for i in s['items']}
    assert by['601398.SH']['suggestion'] == '买入 200 ≈ ¥2,000'
    assert by['518880.SH']['suggestion'] == '卖出 300 ≈ ¥3,000'
    assert by['600036.SH']['action'] == 'hold'


def test_allocation_explains_a_plan_based_on_assumed_capital(monkeypatch):
    """没有持仓记录时表里全是「买入」，不说明的话会以为是按自己的账户算的。"""
    assert '建仓方案' in _alloc(monkeypatch, first=True)['note']


def test_allocation_reports_missing_data(monkeypatch):
    s = _alloc(monkeypatch, ok=False, reason='518880.SH 没有日线数据')
    assert all(not i['ok'] and '518880' in i['reason'] for i in s['items'])


# ── 立即推送 ──────────────────────────────────────────────

def test_push_skips_disabled_and_reports_it(monkeypatch):
    """关掉的策略必须如实标注 skipped_disabled，不能报成 sent。"""
    monkeypatch.setattr(sv, 'notify_enabled', lambda key: key != 'notify.deep_grid')
    called = []

    class _Fake:
        allocation_signals_update = staticmethod(lambda force: called.append(f'alloc force={force}'))
        signals_update = staticmethod(lambda: called.append('mr'))
        grid_signals_update = staticmethod(lambda: called.append('dg'))

    import crawler.core.signal_tasks as real
    monkeypatch.setattr(real, 'allocation_signals_update', _Fake.allocation_signals_update)
    monkeypatch.setattr(real, 'signals_update', _Fake.signals_update)
    monkeypatch.setattr(real, 'grid_signals_update', _Fake.grid_signals_update)

    res = sv.push_now()['results']
    assert res['allocation'] == 'sent'
    assert res['mean_reversion'] == 'sent'
    assert res['deep_grid'] == 'skipped_disabled'
    # 被关掉的那个根本没被调用；固定配比平时不发，手动推送要强制报一次现状
    assert called == ['alloc force=True', 'mr']


def test_push_reports_error_without_aborting_the_rest(monkeypatch):
    monkeypatch.setattr(sv, 'notify_enabled', lambda key: True)
    called = []

    def _boom():
        raise RuntimeError('telegram 挂了')

    import crawler.core.signal_tasks as real
    monkeypatch.setattr(real, 'allocation_signals_update', lambda force: _boom())
    monkeypatch.setattr(real, 'signals_update', lambda: called.append('mr'))
    monkeypatch.setattr(real, 'grid_signals_update', lambda: called.append('dg'))

    res = sv.push_now()['results']
    assert res['allocation'].startswith('error')
    assert res['mean_reversion'] == 'sent' and res['deep_grid'] == 'sent'
    assert called == ['mr', 'dg']
