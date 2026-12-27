"""已启用策略运行时视图（server/services/activation_runtime.py）单元测试。

这一层回答的是「这条配置现在到底拿什么在跑」。它与 strategy_activations 表里
存的**不是一回事**——以一条 deep-grid @ 600036.SH 的启用记录为例：

    表里 strategy_version=None，实际加载 v4
    表里 params 只有 1 项，实际生效 3 项（另两项走默认值）
    表里现金 5 万 / 持仓 600 股，实际重放资金 73,316（= 50,000 + 600 × 38.86）

所以重点测的是**「算不出来」不能伪装成「没有」**：空参数列表和加载失败必须能
分辨，后者会让人以为一切正常。
"""
import os
import sys

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)
# em-backtrader 不在包路径上。**必须在这里显式挂**：否则本文件只有在同一次
# 会话里先跑过 ib_connect.executor（它在 import 时会挂）才能通过——那种绿
# 是靠用例顺序偶然得来的，单独跑就 ModuleNotFoundError。
sys.path.insert(0, os.path.join(_ROOT, 'em-backtrader'))

from server.services import activation_runtime as rt  # noqa: E402


def _act(**kw):
    base = dict(id=1, strategy_id='s1', ticker='AAPL', params={},
                holding_shares=0, available_cash=100_000.0, replay_start='2024-01-01')
    base.update(kw)
    return base


@pytest.fixture
def no_prices(monkeypatch):
    monkeypatch.setattr(rt, '_price_facts', lambda t, s: {
        'start': None, 'end': None, 'bars': 0, 'last_price': None})


@pytest.fixture
def some_prices(monkeypatch):
    monkeypatch.setattr(rt, '_price_facts', lambda t, s: {
        'start': '2024-01-02', 'end': '2026-08-07', 'bars': 629, 'last_price': 38.86})


# ── 没有行情 = 跑不起来，不是"没有参数" ───────────────────

def test_missing_price_data_is_an_error_not_an_empty_view(no_prices):
    """没有行情策略就跑不起来。若只返回空参数列表，页面会显示成"这条没参数"，
    看上去一切正常——而它其实一个信号也产生不了。"""
    out = rt.runtime_of(_act())
    assert out['error'] and 'AAPL' in out['error']
    assert '2024-01-01' in out['error']          # 要指出是从哪个起点起没数据
    assert out['params_effective'] == []


def test_error_view_still_reports_capital(no_prices):
    """即使跑不起来，你填的资金也该显示出来——排查时第一个要看的就是它。"""
    out = rt.runtime_of(_act(available_cash=250_000.0))
    assert out['capital'] == pytest.approx(250_000.0)


# ── 资金与执行器同源 ──────────────────────────────────────

def test_capital_matches_what_the_executor_would_use(some_prices, monkeypatch):
    """页面显示的资金必须与执行器真正喂给 cerebro 的是同一个数。"""
    from ib_connect.executor import replay_capital
    monkeypatch.setattr(rt, 'runtime_of', rt.runtime_of)   # 不打桩，走真实路径
    out = rt.runtime_of(_act(holding_shares=600, available_cash=50_000.0))
    expected = replay_capital(600, 50_000.0, 38.86)['capital']
    assert out['capital'] == pytest.approx(expected)
    assert out['capital'] == pytest.approx(50_000 + 600 * 38.86)


def test_fallback_capital_is_flagged(some_prices):
    out = rt.runtime_of(_act(holding_shares=0, available_cash=0))
    assert out['capital_is_fallback'] is True
    assert '与你的账户无关' in out['capital_note']


# ── 策略加载失败要如实报告 ────────────────────────────────

def test_strategy_load_failure_is_reported(some_prices, monkeypatch):
    """未扫描/脚本缺失时不能静默返回空参数——那与"这策略没参数"无法区分。"""
    import strategy_loader
    monkeypatch.setattr(strategy_loader, 'resolve_active',
                        lambda sid: (_ for _ in ()).throw(ValueError('未知策略：s1')))
    out = rt.runtime_of(_act())
    assert out['error'] and '未知策略' in out['error']
    assert out['params_effective'] == []


# ── 批量：一条坏的不该让整页空白 ──────────────────────────

def test_with_runtime_isolates_failures(monkeypatch):
    def flaky(a):
        if a['ticker'] == 'BAD':
            raise RuntimeError('炸了')
        return {'params_effective': [], 'strategy_version_running': 4, 'capital': 1.0,
                'capital_note': '', 'capital_is_fallback': False, 'data': {}, 'error': None}

    monkeypatch.setattr(rt, 'runtime_of', flaky)
    out = rt.with_runtime([_act(ticker='OK'), _act(ticker='BAD')])
    assert out[0]['runtime']['strategy_version_running'] == 4
    assert '炸了' in out[1]['runtime']['error']          # 坏的那条如实报错
    assert len(out) == 2                                  # 但两条都回来了


def test_with_runtime_failure_shape_matches_success_shape(monkeypatch):
    """失败分支返回的字段要与成功时一致，否则前端读 runtime.capital 会崩。"""
    monkeypatch.setattr(rt, 'runtime_of',
                        lambda a: (_ for _ in ()).throw(RuntimeError('x')))
    bad = rt.with_runtime([_act()])[0]['runtime']
    for k in ('params_effective', 'strategy_version_running', 'capital',
              'capital_note', 'capital_is_fallback', 'data', 'error'):
        assert k in bad
