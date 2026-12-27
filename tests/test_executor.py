"""自动/手动执行分派（ib_connect/executor.py）单元测试。

**绝不连 IB、绝不下真单**：下单函数一律注入假的，Telegram 与信号提取全部打桩。
这里验的是分派与降级逻辑：
  - 手动模式只提醒，永不下单
  - A 股即使被配成 auto 也必须降级（启用时该拦住，这里是兜底）
  - 风控拒绝时要落流水并告警，且**不能**下单
  - 下单异常要落流水，不能把异常吞掉当成功
"""
import os
import sqlite3
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from crawler.db import activations as act_db  # noqa: E402
from ib_connect import executor as ex  # noqa: E402


@pytest.fixture
def tmp_db(tmp_path, monkeypatch):
    """把 activations 用的 get_conn 指到临时库，绝不写开发库。"""
    path = str(tmp_path / 'act.db')

    def _conn():
        c = sqlite3.connect(path)
        c.execute('PRAGMA busy_timeout=5000')
        return c

    monkeypatch.setattr(act_db, 'get_conn', _conn)
    act_db.init_activation_tables()
    return path


@pytest.fixture
def quiet(monkeypatch):
    """吞掉 Telegram，并记录推送内容供断言。"""
    sent = []
    monkeypatch.setattr(ex, '_notify', lambda text: sent.append(text))
    return sent


def _signal(monkeypatch, sig):
    monkeypatch.setattr(ex, '_load_signal', lambda a: sig)


BUY = {'date': '2026-08-05', 'action': 'BUY', 'size': 10, 'price': 100.0, 'position': 0}


def _activation(tmp_db, **kw):
    base = dict(strategy_id='s1', ticker='AAPL', mode='manual', params={})
    base.update(kw)
    # auto 模式必须带实际持仓/资金——不知道持仓就无法判断卖单是平仓还是开空
    if base.get('mode') == 'auto':
        base.setdefault('available_cash', 1_000_000.0)
        base.setdefault('holding_shares', 1_000)
        # 重放起点同样必填：起点不同会走出不同交易史，进而给出不同的信号
        base.setdefault('replay_start', '2024-01-01')
    return act_db.upsert_activation(**base)


# ── 重放资金 ──────────────────────────────────────────────
# 这个数决定整段交易史（实测：2 万时无信号、10 万时 SELL 330 股），
# 而且执行器与「运行中」页共用它——两处各算各的就会出现
# 「页面写着一个数、实盘按另一个数出信号」。

def test_replay_capital_is_cash_plus_holdings_at_market():
    r = ex.replay_capital(600, 50_000.0, 38.86)
    assert r['capital'] == pytest.approx(50_000 + 600 * 38.86)
    assert r['is_fallback'] is False
    assert '600' in r['note'] and '38.86' in r['note']


def test_replay_capital_cash_only():
    assert ex.replay_capital(0, 20_000.0, 38.86)['capital'] == pytest.approx(20_000.0)


def test_replay_capital_shares_only():
    r = ex.replay_capital(100, 0, 50.0)
    assert r['capital'] == pytest.approx(5_000.0) and r['is_fallback'] is False


@pytest.mark.parametrize('held,cash,px', [(0, 0, 38.86), (None, None, 38.86), (0, 0, None)])
def test_replay_capital_falls_back_and_says_so(held, cash, px):
    """没填持仓与资金时按虚构账户重放。**必须标出来**——那样推出来的是
    「另一个账户该怎么做」，不标注就会被当成为你算的。"""
    r = ex.replay_capital(held, cash, px)
    assert r['capital'] == ex.FALLBACK_CAPITAL
    assert r['is_fallback'] is True
    assert '虚构' in r['note'] and '与你的账户无关' in r['note']


# ── 无信号 ────────────────────────────────────────────────

def test_no_signal_does_nothing(tmp_db, quiet, monkeypatch):
    _signal(monkeypatch, None)
    a = _activation(tmp_db)
    res = ex.execute_activation(a, place_order_fn=lambda *x: pytest.fail('不该下单'))
    assert res['action'] == 'no_signal'
    assert quiet == []


# ── 策略没跑起来 ≠ 今天没信号 ─────────────────────────────

def test_strategy_failure_alerts_instead_of_looking_like_no_signal(tmp_db, quiet,
                                                                   monkeypatch):
    """**本项目最容易踩的坑**：参数写错 → 策略跑不起来 → 过去返回 None，
    与"今天不该下单"完全同一个结果，于是 Telegram 静默、日志一句「今日无下单
    意图」。你会以为一切正常，实际它已经连续数周没跑起来过。"""
    def boom(_a):
        raise ex.SignalUnavailable("AttributeError: 策略无此参数 vol_weigth")

    monkeypatch.setattr(ex, '_load_signal', boom)
    a = _activation(tmp_db, mode='manual')
    res = ex.execute_activation(a, place_order_fn=lambda *x: pytest.fail('不该下单'))

    assert res['action'] == 'error'          # 不是 no_signal
    assert 'vol_weigth' in res['detail']
    assert quiet and '策略未能运行' in quiet[0]
    # 必须落流水：日志会滚动丢失，"上周起就没信号了"要能查得到
    rows = act_db.recent_orders()
    assert len(rows) == 1
    assert rows[0]['status'] == 'error' and rows[0]['action'] == 'ERROR'


def test_missing_price_data_is_reported_not_silent(tmp_db, quiet, monkeypatch):
    """无行情同样属于"没跑起来"。过去是 logger.warning 后静默返回。"""
    monkeypatch.setattr(ex, '_load_signal',
                        lambda a: (_ for _ in ()).throw(ex.SignalUnavailable('无行情数据')))
    a = _activation(tmp_db, mode='manual')
    res = ex.execute_activation(a, place_order_fn=lambda *x: pytest.fail('不该下单'))
    assert res['action'] == 'error' and '无行情' in res['detail']
    assert quiet and '不是「今天没信号」' in quiet[0]


# ── 手动模式 ──────────────────────────────────────────────

def test_manual_mode_notifies_and_never_orders(tmp_db, quiet, monkeypatch):
    _signal(monkeypatch, BUY)
    a = _activation(tmp_db, mode='manual')
    res = ex.execute_activation(a, place_order_fn=lambda *x: pytest.fail('手动模式不该下单'))
    assert res['action'] == 'manual_notified'
    assert len(quiet) == 1 and '手动执行提醒' in quiet[0]


# ── A 股降级 ──────────────────────────────────────────────

def test_a_share_auto_is_downgraded_not_ordered(tmp_db, quiet, monkeypatch):
    """A 股无法经 IB 下单。即使配成 auto 也必须降级为提醒，且不能静默丢弃信号。"""
    _signal(monkeypatch, BUY)
    a = _activation(tmp_db, ticker='600036.SH', mode='auto', wf_verdict='PASS',
                    max_order_value=100_000, max_orders_per_day=5)
    res = ex.execute_activation(a, place_order_fn=lambda *x: pytest.fail('A 股不该下单'))
    assert res['action'] == 'downgraded_manual'
    assert quiet and '无法自动下单' in quiet[0]
    rows = act_db.recent_orders()
    assert len(rows) == 1 and rows[0]['status'] == 'rejected'


# ── 自动模式：放行 ────────────────────────────────────────

def test_auto_places_limit_order_and_records(tmp_db, quiet, monkeypatch):
    _signal(monkeypatch, BUY)
    a = _activation(tmp_db, mode='auto', wf_verdict='PASS',
                    max_order_value=100_000, max_orders_per_day=5, whitelist='AAPL')
    seen = {}

    def fake_place(ticker, action, qty, limit_price, account):
        seen.update(ticker=ticker, action=action, qty=qty,
                    limit_price=limit_price, account=account)
        return 4242

    res = ex.execute_activation(a, place_order_fn=fake_place)
    assert res['action'] == 'placed' and '#4242' in res['detail']
    # 买单限价应高于参考价（30bp 上浮），且必须是限价而非市价
    assert seen['limit_price'] == pytest.approx(100.30)
    assert seen['account'] == 'paper'
    rows = act_db.recent_orders()
    assert rows[0]['status'] == 'placed' and rows[0]['ib_order_id'] == 4242
    assert quiet and '已自动下单' in quiet[0]


# ── 自动模式：风控拦截 ────────────────────────────────────

def test_auto_rejected_by_value_limit_does_not_order(tmp_db, quiet, monkeypatch):
    _signal(monkeypatch, BUY)
    a = _activation(tmp_db, mode='auto', wf_verdict='PASS',
                    max_order_value=100, max_orders_per_day=5)   # 10×100.3 远超 100
    res = ex.execute_activation(a, place_order_fn=lambda *x: pytest.fail('超限不该下单'))
    assert res['action'] == 'rejected' and '单笔金额' in res['detail']
    assert act_db.recent_orders()[0]['status'] == 'rejected'
    assert quiet and '风控拦下' in quiet[0]


def test_auto_rejected_when_not_in_whitelist(tmp_db, quiet, monkeypatch):
    _signal(monkeypatch, BUY)
    a = _activation(tmp_db, ticker='TSLA', mode='auto', wf_verdict='PASS',
                    max_order_value=100_000, max_orders_per_day=5, whitelist='AAPL,SPY')
    res = ex.execute_activation(a, place_order_fn=lambda *x: pytest.fail('白名单外不该下单'))
    assert res['action'] == 'rejected' and '白名单' in res['detail']


def test_daily_limit_counts_only_placed_orders(tmp_db, quiet, monkeypatch):
    """被拒绝的不该计入当日笔数，否则一次误判会连带锁死当天。"""
    _signal(monkeypatch, BUY)
    a = _activation(tmp_db, mode='auto', wf_verdict='PASS',
                    max_order_value=100_000, max_orders_per_day=1)
    act_db.record_order(a['id'], 'AAPL', 'BUY', 1, status='rejected', reason='演练')
    res = ex.execute_activation(a, place_order_fn=lambda *x: 7)
    assert res['action'] == 'placed'          # 那条 rejected 不占额度

    res2 = ex.execute_activation(a, place_order_fn=lambda *x: pytest.fail('已达上限'))
    assert res2['action'] == 'rejected' and '上限 1' in res2['detail']


# ── 下单异常 ──────────────────────────────────────────────

def test_order_error_is_recorded_not_swallowed(tmp_db, quiet, monkeypatch):
    _signal(monkeypatch, BUY)
    a = _activation(tmp_db, mode='auto', wf_verdict='PASS',
                    max_order_value=100_000, max_orders_per_day=5)

    def boom(*args):
        raise ConnectionError('IB Gateway 未连接')

    res = ex.execute_activation(a, place_order_fn=boom)
    assert res['action'] == 'error' and 'IB Gateway' in res['detail']
    assert act_db.recent_orders()[0]['status'] == 'error'
    assert quiet and '下单失败' in quiet[0]


# ── 批量 ──────────────────────────────────────────────────

def test_run_all_isolates_failures(tmp_db, quiet, monkeypatch):
    """一个配置炸了不能拖垮其余——否则某天某策略出问题会让全部停止执行。"""
    _activation(tmp_db, strategy_id='ok', ticker='AAPL', mode='manual')
    _activation(tmp_db, strategy_id='bad', ticker='SPY', mode='manual')

    def flaky(a):
        if a['strategy_id'] == 'bad':
            raise RuntimeError('信号炸了')
        return BUY

    monkeypatch.setattr(ex, '_load_signal', flaky)
    out = ex.run_all()
    by = {r['strategy_id']: r for r in out}
    # 关键：坏的那个如实报 error，好的那个照常完成，且两条都回来了
    assert by['ok']['action'] == 'manual_notified'
    assert by['bad']['action'] == 'error' and '信号炸了' in by['bad']['detail']
    assert len(out) == 2


def test_paused_activations_are_skipped(tmp_db, quiet, monkeypatch):
    _signal(monkeypatch, BUY)
    _activation(tmp_db, strategy_id='p', ticker='AAPL', mode='manual')
    act_db.set_status('p', 'AAPL', act_db.STATUS_PAUSED)
    assert ex.run_all(place_order_fn=lambda *x: pytest.fail('已暂停不该执行')) == []


def test_editing_a_paused_activation_does_not_resume_it(tmp_db, quiet, monkeypatch):
    """🔴「暂停 → 编辑 → 保存」保存那一下不能自动恢复运行。

    先暂停正是为了避开 17:00 的执行窗口；如果保存即恢复，那道防护从第一天
    就不成立，而且是静默的——你以为它还停着。
    """
    _signal(monkeypatch, BUY)
    _activation(tmp_db, strategy_id='p', ticker='AAPL', mode='manual',
                available_cash=100_000.0)
    act_db.set_status('p', 'AAPL', act_db.STATUS_PAUSED)

    # 模拟一次编辑：改了可投入资金后保存
    act_db.upsert_activation(strategy_id='p', ticker='AAPL', mode='manual',
                             params={}, available_cash=250_000.0)

    a = act_db.get_activation('p', 'AAPL')
    assert a['available_cash'] == 250_000.0        # 改动生效了
    assert a['status'] == act_db.STATUS_PAUSED     # 但没有被恢复运行
    assert ex.run_all(place_order_fn=lambda *x: pytest.fail('仍在暂停中')) == []


def test_explicit_status_still_wins(tmp_db, quiet, monkeypatch):
    """显式传 status 时以调用方为准——「保存并启用」要能走通。"""
    _activation(tmp_db, strategy_id='p', ticker='AAPL', mode='manual')
    act_db.set_status('p', 'AAPL', act_db.STATUS_PAUSED)
    act_db.upsert_activation(strategy_id='p', ticker='AAPL', mode='manual',
                             params={}, available_cash=1000.0,
                             status=act_db.STATUS_ACTIVE)
    assert act_db.get_activation('p', 'AAPL')['status'] == act_db.STATUS_ACTIVE


def test_new_activation_defaults_to_active(tmp_db):
    """不传 status 的新建仍应是启用态——保留状态的改动不能顺手改掉新建语义。"""
    a = _activation(tmp_db, strategy_id='fresh', ticker='AAPL', mode='manual')
    assert a['status'] == act_db.STATUS_ACTIVE


# ── 运行中不许改 ──────────────────────────────────────────

def test_editing_a_running_activation_is_refused(tmp_db):
    """改动必须先暂停：17:00 的执行与编辑是竞态，而且资金/起点/参数任何一项
    变动都可能让信号反向——运行中静默换配置等于你以为在跑 A、实际在跑 B。"""
    _activation(tmp_db, strategy_id='r', ticker='AAPL', mode='manual',
                available_cash=100_000.0)
    with pytest.raises(act_db.ActivationLocked) as ei:
        act_db.upsert_activation(strategy_id='r', ticker='AAPL', mode='manual',
                                 params={}, available_cash=999_999.0)
    assert '先暂停' in str(ei.value)
    # 拒绝必须是**原子**的：不能改了一半才发现不该改
    assert act_db.get_activation('r', 'AAPL')['available_cash'] == 100_000.0


def test_explicit_status_cannot_bypass_the_running_lock(tmp_db):
    """带上 status='active' 也不能豁免，否则那就成了一条绕过路径。"""
    _activation(tmp_db, strategy_id='r', ticker='AAPL', mode='manual')
    with pytest.raises(act_db.ActivationLocked):
        act_db.upsert_activation(strategy_id='r', ticker='AAPL', mode='manual',
                                 params={}, available_cash=1.0,
                                 status=act_db.STATUS_ACTIVE)


def test_paused_activation_can_be_edited(tmp_db):
    """暂停后正常放行——这是「停止后能编辑」的主路径。"""
    _activation(tmp_db, strategy_id='r', ticker='AAPL', mode='manual')
    act_db.set_status('r', 'AAPL', act_db.STATUS_PAUSED)
    act_db.upsert_activation(strategy_id='r', ticker='AAPL', mode='manual',
                             params={}, available_cash=888.0)
    assert act_db.get_activation('r', 'AAPL')['available_cash'] == 888.0


def test_lock_is_a_valueerror_for_existing_callers(tmp_db):
    """既有调用方普遍 `except ValueError`，锁必须仍能被它们接住。"""
    _activation(tmp_db, strategy_id='r', ticker='AAPL', mode='manual')
    with pytest.raises(ValueError):
        act_db.upsert_activation(strategy_id='r', ticker='AAPL', mode='manual',
                                 params={}, available_cash=1.0)


def test_creating_a_different_ticker_is_unaffected(tmp_db):
    """锁只针对同一 (策略, 标的)；别把新建也一起挡了。"""
    _activation(tmp_db, strategy_id='r', ticker='AAPL', mode='manual')
    a = _activation(tmp_db, strategy_id='r', ticker='SPY', mode='manual')
    assert a['status'] == act_db.STATUS_ACTIVE
