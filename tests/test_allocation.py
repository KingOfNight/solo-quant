"""固定配比：纯逻辑（strategies/allocation）、信号脚本与推送任务。不打网络、不读写真实库、不发 Telegram。"""
import datetime as dt
import json
import os
import sys

import pandas as pd
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, 'em-backtrader'), os.path.join(ROOT, 'scripts')]

import allocation_signal as sig  # noqa: E402
import crawler.core.signal_tasks as tasks  # noqa: E402
import utils.notifier as notifier  # noqa: E402
from strategies import allocation as al  # noqa: E402

ICBC, CMB, BOND, GOLD = '601398.SH', '600036.SH', '511010.SH', '518880.SH'
PX = {ICBC: 8.81, CMB: 43.92, BOND: 140.726, GOLD: 7.375}


def held(total, **share):
    """按给定占比（不取整手）造一份持仓，返回 (shares, cash)。"""
    w = {ICBC: share['icbc'], CMB: share['cmb'], BOND: share['bond'], GOLD: share['gold']}
    return {t: int(v * total / PX[t]) for t, v in w.items()}, total * (1 - sum(w.values()))


# ── 纯逻辑 ───────────────────────────────────────────────

def test_targets_are_60_20_20():
    assert sum(al.TARGETS.values()) == pytest.approx(1.0)
    assert al.TARGETS[ICBC] + al.TARGETS[CMB] == pytest.approx(0.60)
    assert set(al.NAMES) == set(al.TARGETS)


def test_no_trade_inside_the_band():
    assert al.rebalance(*held(1e6, icbc=.30, cmb=.345, bond=.18, gold=.175), PX) == {}


def test_drift_beyond_the_band_is_brought_back():
    shares, cash = held(1e6, icbc=.29, cmb=.36, bond=.18, gold=.17)
    trades = al.rebalance(shares, cash, PX)
    assert trades[CMB] < 0 and trades[GOLD] > 0
    assert all(d % al.LOT_SIZE == 0 for d in trades.values())
    after, left = al.apply(shares, cash, PX, trades)
    assert left >= 0 and min(after.values()) >= 0
    assert al.max_drift(after, left, PX) < 0.02


@pytest.mark.parametrize('capital', [50_000, 100_000, 150_000, 200_000, 500_000, 1_000_000])
def test_freshly_built_portfolio_does_not_trigger_again(capital):
    """整手凑不准时也不能反复触发。

    回归两个坑：20 万本金现金不够时砍掉一整手国债 ETF，21% 掉到 14%；10 万本金国债 ETF
    怎么凑都差 5 个点以上，只看偏离会天天触发（13 年 176 次）。
    """
    shares, cash = al.apply({}, capital, PX, al.plan({}, capital, PX))
    assert cash >= 0
    assert al.rebalance(shares, cash, PX) == {}


def test_odd_lots_are_never_oversold():
    """送股会留下零头。卖单也必须整手，且不能超过持有的整手数。"""
    shares = {ICBC: 160, CMB: 1955, BOND: 0, GOLD: 0}
    trades = al.plan(shares, 0.0, {**PX, ICBC: 90_000.0})     # 工行远超目标，且只有 1 手可卖
    assert trades[ICBC] == -100 and trades.get(CMB, 0) % al.LOT_SIZE == 0


def test_buys_are_funded_by_sells_when_there_is_no_cash():
    shares, _ = held(1e6, icbc=.20, cmb=.40, bond=.20, gold=.20)
    trades = al.rebalance(shares, 0.0, PX)
    assert trades[CMB] < 0 < trades[ICBC]
    assert al.apply(shares, 0.0, PX, trades)[1] >= 0


def test_simulate_trades_on_the_next_open_and_credits_dividends():
    days = [dt.date(2026, 1, d) for d in (5, 6, 7, 8)]
    flat = {t: [10.0] * 4 for t in al.TARGETS}
    close = {**flat, CMB: [10.0, 20.0, 20.0, 20.0]}           # 第 2 天收盘招行翻倍 → 触发
    opens = {**flat, CMB: [10.0, 10.0, 20.0, 20.0]}
    divs = {t: [0.0] * 4 for t in al.TARGETS}
    divs[ICBC] = [0.0, 0.0, 0.0, 1.0]
    navs, triggers = al.simulate(days, opens, close, divs, capital=100_000, cash_rate=0.0)
    assert triggers == [days[1]]                              # 只触发一次，第 3 天开盘已调回
    held_icbc = round((navs[3] - navs[2]) / 1.0)              # 第 4 天只有股息带来变化
    assert held_icbc * 10 == pytest.approx(0.30 * navs[2], rel=0.02)


# ── 信号脚本 ─────────────────────────────────────────────

class D:
    """一笔分红。"""
    def __init__(self, day, dps):
        self.ex_date, self.dps = dt.date.fromisoformat(day), dps


OLD = [D('2020-01-02', 0.1)]             # 很久以前的分红：能取到数据，但都已算过


@pytest.fixture
def desk(monkeypatch):
    """假的行情、设置库与分红。desk['last'] 改各标的最新日期，desk['kv'] 是设置库。"""
    state = {'last': dict.fromkeys(al.TARGETS, '2026-12-23'), 'px': dict(PX), 'kv': {},
             'divs': {t: OLD for t in al.TARGETS if t != GOLD}}

    def prices(ticker, start=None, interval='1d'):
        last = state['last'][ticker]
        return pd.DataFrame({'close': [state['px'][ticker]]}, index=[last]) if last else pd.DataFrame()

    monkeypatch.setattr(sig, 'query_prices', prices)
    monkeypatch.setattr(sig, 'get_value', state['kv'].get)
    monkeypatch.setattr(sig, 'set_value', state['kv'].__setitem__)
    monkeypatch.setattr(sig, 'fetch_dividends', lambda t: state['divs'].get(t, []))
    return state


def hold(desk, shares, cash=0.0, as_of='2026-07-01'):
    desk['kv'][sig._HOLDINGS_KEY] = json.dumps({'shares': shares, 'cash': cash, 'as_of': as_of})


def test_first_run_gives_a_building_plan_and_changes_nothing(desk):
    r = sig.compute()
    assert r['first'] and set(r['trades']) == set(al.TARGETS)
    assert desk['kv'] == {}
    assert '建仓方案' in sig.format_telegram(r) and '¥200,000' in sig.format_telegram(r)


def test_unavailable_dividends_are_not_counted_as_zero(desk):
    """当成 0 的话，一旦当天调仓，这笔股息就从记录里永久消失。黄金 ETF 从不分红，空列表是正常的。"""
    hold(desk, {ICBC: 7000, GOLD: 5500})
    desk['divs'] = {ICBC: OLD}
    assert sig.compute()['ok'] is True
    desk['divs'] = {}
    assert '分红数据取不到' in sig.compute()['reason']


def test_dividends_since_last_rebalance_are_counted_once(desk):
    hold(desk, {ICBC: 7000, CMB: 1400, BOND: 300, GOLD: 5500}, cash=1000.0, as_of='2026-07-10')
    desk['divs'] = {ICBC: OLD, BOND: OLD, CMB: [
                          D('2026-07-10', 9.0),        # 调仓当天及以前：已经算过
                          D('2026-10-21', 1.0),        # 之后到账：计入
                          D('2026-12-24', 9.0)]}       # 还没除权：不计
    r = sig.compute()
    assert r['dividends'] == pytest.approx(1400.0)
    assert r['cash'] == pytest.approx(2400.0)


def test_rebalance_message_lists_sells_before_buys(desk):
    hold(desk, {ICBC: 6800, CMB: 1900, BOND: 200, GOLD: 4600})
    r = sig.compute()
    text = sig.format_telegram(r)
    assert '该调仓了' in text and '招商银行 占' in text and '高于目标 30%' in text
    assert text.index('卖出') < text.index('买入')


def test_slowest_quote_decides_the_signal_day(desk):
    desk['last'][GOLD] = '2026-12-22'
    assert sig.compute()['date'] == '2026-12-22'


def test_missing_quotes_are_reported_not_guessed(desk):
    desk['last'][BOND] = None
    r = sig.compute()
    assert r['ok'] is False and '国债ETF' in r['reason']


# ── 推送任务 ─────────────────────────────────────────────

@pytest.fixture
def push(desk, monkeypatch):
    """返回发出的消息列表；push.ok 控制是否送达。"""
    class Sent(list):
        ok, enabled = True, True
    sent = Sent()
    monkeypatch.setattr(tasks, '_scripts_on_path', lambda: None)
    monkeypatch.setattr(tasks, '_last_trading_day', lambda today: '2026-12-23')
    monkeypatch.setattr(tasks, 'notify_enabled', lambda key: sent.enabled)
    monkeypatch.setattr(notifier, 'is_configured', lambda: True)
    monkeypatch.setattr(notifier, 'send_message', lambda text, **k: sent.append(text) or sent.ok)
    return sent


BALANCED = {ICBC: 6800, CMB: 1400, BOND: 300, GOLD: 5400}


def test_silent_when_nothing_to_do(desk, push):
    hold(desk, BALANCED)
    assert tasks.allocation_signals_update() is None and push == []


def test_manual_push_reports_status_without_touching_the_record(desk, push):
    hold(desk, BALANCED)
    before = dict(desk['kv'])
    assert tasks.allocation_signals_update(force=True) is True
    assert '不用调仓' in push[0] and desk['kv'] == before


def test_record_moves_only_after_delivery(desk, push):
    push.ok = False
    assert tasks.allocation_signals_update() is False and desk['kv'] == {}
    push.ok = True
    assert tasks.allocation_signals_update() is True
    assert json.loads(desk['kv'][sig._HOLDINGS_KEY])['as_of'] == '2026-12-23'
    assert tasks.allocation_signals_update() is None          # 照做之后就安静了
    assert len(push) == 2


def test_stale_quotes_are_not_acted_on(desk, push):
    desk['last'] = dict.fromkeys(al.TARGETS, '2026-12-22')
    assert tasks.allocation_signals_update() is None and push == []
    tasks.allocation_signals_update(force=True)
    assert '数据过期' in push[0] and desk['kv'] == {}


def test_failure_is_announced_because_silence_means_ok(desk, push):
    desk['last'][BOND] = None
    assert tasks.allocation_signals_update() is False
    assert len(push) == 1 and '计算失败' in push[0]


def test_muted_means_muted_even_on_failure(desk, push):
    push.enabled, desk['last'][BOND] = False, None
    assert tasks.allocation_signals_update() is False and push == []
