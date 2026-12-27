"""17:00 A 股信号槽位按信号日去重（crawler/core/scheduler.py）。

全部打桩：不打网络、不读写真实库、不真的 sleep。

背景：槽位每天都跑，周末/节假日没有新 bar，三条信号与上一交易日逐字相同——
2026-08-05 起 60 轮推送里 20 轮是原样重发。要锁死的行为：
  - 同一信号日只成功推一次；
  - 推送失败不记账，下一轮补发（周末那轮从「重发」变成「补发」）；
  - 数据过期时照发（带过期警告）且不记账；
  - 去重只拦三条信号，已启用策略与数据对账照常执行。
"""
import os
import sys
import types

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import crawler.core.scheduler as sch  # noqa: E402
import crawler.core.signal_tasks as st  # noqa: E402


@pytest.fixture
def store(monkeypatch):
    kv = {}
    monkeypatch.setattr(sch, 'get_value', lambda k: kv.get(k))
    monkeypatch.setattr(sch, 'set_value', lambda k, v: kv.__setitem__(k, v))
    return kv


def _counter(*returns):
    """依次返回 returns 里的值，并记录被调用次数。"""
    seq = list(returns)

    def fn():
        fn.calls += 1
        return seq.pop(0) if len(seq) > 1 else seq[0]
    fn.calls = 0
    return fn


# ── _push_once ────────────────────────────────────────────

def test_same_signal_day_is_pushed_once(store):
    fn = _counter(True)
    sch._push_once('mean_reversion', fn, '2026-11-06')
    sch._push_once('mean_reversion', fn, '2026-11-06')
    assert fn.calls == 1
    assert store['push.cn_signal_day.mean_reversion'] == '2026-11-06'


def test_new_trading_day_is_pushed(store):
    store['push.cn_signal_day.deep_grid'] = '2026-11-05'
    fn = _counter(True)
    sch._push_once('deep_grid', fn, '2026-11-06')
    assert fn.calls == 1
    assert store['push.cn_signal_day.deep_grid'] == '2026-11-06'


def test_failed_push_is_not_recorded_and_retried_next_round(store):
    fn = _counter(False, True)
    sch._push_once('allocation', fn, '2026-11-06')
    assert 'push.cn_signal_day.allocation' not in store
    sch._push_once('allocation', fn, '2026-11-06')
    assert fn.calls == 2
    assert store['push.cn_signal_day.allocation'] == '2026-11-06'


def test_skipped_by_toggle_is_not_recorded(store):
    """返回 None（开关关闭/未配置）不算送达——之后重新打开开关要能推出来。"""
    sch._push_once('deep_grid', _counter(None), '2026-11-06')
    assert store == {}


def test_stale_data_always_pushes_and_never_records(store):
    fn = _counter(True)
    sch._push_once('mean_reversion', fn, None)
    sch._push_once('mean_reversion', fn, None)
    assert fn.calls == 2
    assert store == {}


def test_record_failure_does_not_raise(monkeypatch):
    monkeypatch.setattr(sch, 'get_value', lambda k: None)

    def _boom(k, v):
        raise RuntimeError('database is locked')
    monkeypatch.setattr(sch, 'set_value', _boom)
    sch._push_once('mean_reversion', _counter(True), '2026-11-06')   # 不抛即通过


# ── cn_signals_update 编排 ───────────────────────────────

@pytest.fixture
def slot(monkeypatch, store):
    calls = []
    monkeypatch.setattr(sch, '_last_trading_day', lambda today: '2026-11-06')
    monkeypatch.setattr(sch, '_fetch_cn_stocks', lambda: None)
    monkeypatch.setattr(sch.time, 'sleep', lambda s: None)
    for name in ('signals_update', 'grid_signals_update'):
        monkeypatch.setattr(sch, name, lambda n=name: calls.append(n) or True)
    monkeypatch.setattr(sch, 'allocation_signals_update',
                        lambda force: calls.append(f'allocation force={force}') or True)
    for name in ('activated_strategies_update', 'data_correctness_update'):
        monkeypatch.setattr(sch, name, lambda n=name: calls.append(n))
    return calls


def test_weekend_run_skips_the_three_signals_but_runs_the_rest(slot, monkeypatch):
    monkeypatch.setattr(sch, '_cn_data_fresh', lambda day: True)
    sch.cn_signals_update()              # 周五：正常推送
    assert len(slot) == 5
    slot.clear()
    sch.cn_signals_update()              # 周六：最近交易日仍是周五 → 三条信号跳过
    assert slot == ['activated_strategies_update', 'data_correctness_update']


def test_manual_run_bypasses_dedupe_but_still_records(slot, monkeypatch, store):
    """手动 --once --task signals 就是要推：已推过也照推；送达后照常记账。"""
    monkeypatch.setattr(sch, '_cn_data_fresh', lambda day: True)
    sch.cn_signals_update()
    slot.clear()
    sch.cn_signals_update(dedupe=False)
    assert slot.count('signals_update') == 1
    assert 'allocation force=True' in slot          # 手动跑：不用调仓也要报一次现状
    assert store['push.cn_signal_day.mean_reversion'] == '2026-11-06'


def test_stale_trading_day_pushes_every_round(slot, monkeypatch, store):
    monkeypatch.setattr(sch, '_cn_data_fresh', lambda day: False)
    sch.cn_signals_update()
    sch.cn_signals_update()
    assert slot.count('signals_update') == 2
    assert store == {}


# ── 推送函数的返回值约定（槽位据此记账；固定配比见 test_allocation.py）────

def _fake_scripts(monkeypatch, compute_raises=False):
    """用假模块顶掉两个信号脚本（它们在函数体内 import，故替换 sys.modules）。"""
    def _returns(rows):
        def _compute(*a, **k):
            if compute_raises:
                raise RuntimeError('boom')
            return rows
        return _compute

    mr = types.SimpleNamespace(
        compute_signals=_returns([{
            'cfg': {'ticker': 'X'}, 'enter': False, 'exit': False, 'in_pos': False,
            'snapshot': {'date': '2026-11-06', 'close': 1.0, 'rsi': 50.0}}]),
        format_telegram=lambda r: 'mr')
    gs = types.SimpleNamespace(
        compute_signals=_returns([{
            'cfg': {'ticker': 'X'}, 'snapshot': True, 'signal': 'watch',
            'date': '2026-11-06', 'close': 1.0, 'ref': 1.0, 'n_lots': 0}]),
        format_telegram=lambda r: 'grid')
    monkeypatch.setitem(sys.modules, 'next_day_signal_bt', mr)
    monkeypatch.setitem(sys.modules, 'grid_signal', gs)
    monkeypatch.setattr(st, '_scripts_on_path', lambda: None)
    monkeypatch.setattr(st, '_last_trading_day', lambda today: '2026-11-06')


_TASKS = [st.signals_update, st.grid_signals_update]


@pytest.mark.parametrize('task', _TASKS)
@pytest.mark.parametrize('sent, expected', [(True, True), (False, False)])
def test_task_returns_whether_message_was_delivered(monkeypatch, task, sent, expected):
    import utils.notifier as notifier
    _fake_scripts(monkeypatch)
    monkeypatch.setattr(st, 'notify_enabled', lambda k: True)
    monkeypatch.setattr(notifier, 'is_configured', lambda: True)
    monkeypatch.setattr(notifier, 'send_message', lambda *a, **k: sent)
    assert task() is expected


@pytest.mark.parametrize('task', _TASKS)
def test_task_returns_none_when_muted(monkeypatch, task):
    import utils.notifier as notifier
    _fake_scripts(monkeypatch)
    monkeypatch.setattr(st, 'notify_enabled', lambda k: False)
    monkeypatch.setattr(notifier, 'send_message', lambda *a, **k: pytest.fail('不该推送'))
    assert task() is None


@pytest.mark.parametrize('task', _TASKS)
def test_task_returns_false_on_error(monkeypatch, task):
    _fake_scripts(monkeypatch, compute_raises=True)
    monkeypatch.setattr(st, 'notify_enabled', lambda k: True)
    assert task() is False
