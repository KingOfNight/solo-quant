"""策略启用 API（server/routers/activations.py）的状态码映射测试。

只测这一层自己的职责：把存储层的拒绝翻译成正确的 HTTP 语义。业务门禁本身在
crawler/db/activations.py，由 test_executor.py 覆盖。

**为什么值得单独测**：`ActivationLocked` 是 `ValueError` 的子类，两个 except
分支顺序写反就会让 409 静默退化成 400——前端据此区分「填错了」和「得先暂停」，
退化后用户只会看到一句无从下手的报错。这种错误类型检查抓不到。
"""
import os
import sqlite3
import sys

import pytest
from fastapi import HTTPException

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from crawler.db import activations as act_db  # noqa: E402
from server.routers import activations as api  # noqa: E402


@pytest.fixture
def tmp_db(tmp_path, monkeypatch):
    path = str(tmp_path / 'act.db')

    def _conn():
        c = sqlite3.connect(path)
        c.execute('PRAGMA busy_timeout=5000')
        return c

    monkeypatch.setattr(act_db, 'get_conn', _conn)
    act_db.init_activation_tables()
    return path


def _req(**kw):
    base = dict(strategy_id='s1', ticker='AAPL', mode='manual', params={},
                available_cash=100_000.0, replay_start='2024-01-01')
    base.update(kw)
    return api.ActivateReq(**base)


def test_creating_returns_the_activation(tmp_db):
    out = api.activate(_req())
    assert out['ok'] and out['activation']['status'] == act_db.STATUS_ACTIVE


def test_editing_a_running_activation_is_409_not_400(tmp_db):
    """409＝「得先暂停」，是操作顺序而非输入错误。若退化成 400，前端就没法
    给出「先去列表里暂停」这句真正有用的提示。"""
    api.activate(_req())
    with pytest.raises(HTTPException) as ei:
        api.activate(_req(available_cash=999.0))
    assert ei.value.status_code == 409
    assert '先暂停' in ei.value.detail


def test_editing_after_pause_succeeds(tmp_db):
    api.activate(_req())
    act_db.set_status('s1', 'AAPL', act_db.STATUS_PAUSED)
    out = api.activate(_req(available_cash=555.0))
    assert out['activation']['available_cash'] == 555.0
    # 保存不该顺手恢复运行——「先暂停再改」的防护要一直有效到你显式启用
    assert out['activation']['status'] == act_db.STATUS_PAUSED


def test_bad_input_is_still_400(tmp_db):
    """别为了 409 把普通的输入校验也一起改了。"""
    with pytest.raises(HTTPException) as ei:
        api.activate(_req(mode='auto', ticker='600036.SH'))
    assert ei.value.status_code == 400


def test_a_share_cannot_be_auto(tmp_db):
    with pytest.raises(HTTPException) as ei:
        api.activate(_req(mode='auto', ticker='600036.SH'))
    assert 'A 股' in ei.value.detail


def test_list_without_runtime_has_no_runtime_key(tmp_db):
    """默认不带 runtime：那要读行情表并加载策略类，比纯列表贵得多。"""
    api.activate(_req())
    assert 'runtime' not in api.list_all()['activations'][0]


# ── 自动下单的凭据 ────────────────────────────────────────

def _wf_job(monkeypatch, summary, verdict='PASS'):
    from server.services import walkforward as wf
    monkeypatch.setattr(wf, 'get_job', lambda job_id: {
        'id': job_id, 'status': 'completed', 'verdict': verdict, 'summary': summary})


_AUTO = dict(mode='auto', wf_job_id=3, max_order_value=5000.0, max_orders_per_day=1)


def test_pass_judged_by_the_old_rules_cannot_unlock_auto(tmp_db, monkeypatch):
    """旧作业没有和买入持有比较过。不拦的话，改了标准也能拿旧 PASS 绕过去。"""
    _wf_job(monkeypatch, {'oos_windows': 4})
    with pytest.raises(HTTPException) as ei:
        api.activate(_req(**_AUTO))
    assert ei.value.status_code == 400 and '旧标准' in ei.value.detail
    # 手动提醒不受影响，但判定会如实记成旧标准
    assert '旧标准' in api.activate(_req(wf_job_id=3))['activation']['wf_verdict']


def test_pass_judged_by_the_current_rules_unlocks_auto(tmp_db, monkeypatch):
    _wf_job(monkeypatch, {'oos_windows': 4, 'oos_cagr': 20.0, 'hold_cagr': 12.0})
    assert api.activate(_req(**_AUTO))['activation']['mode'] == 'auto'
