"""通知开关存储（crawler/db/settings.py）单元测试。

用临时 sqlite 顶掉真实连接——绝不能让测试写进开发库 quant.db。

重点覆盖降级路径：读失败/键缺失/值非法时**必须回落默认（开）**。若回落成"关"，
推送会悄悄停掉而没有任何报错，是最难察觉的失效方式。
"""
import os
import sqlite3
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from crawler.db import settings as st  # noqa: E402


@pytest.fixture
def tmp_db(tmp_path, monkeypatch):
    """把 settings 模块用的 get_conn 指到临时库。"""
    path = str(tmp_path / 'test_settings.db')

    def _conn():
        c = sqlite3.connect(path)
        c.execute('PRAGMA busy_timeout=5000')
        return c

    monkeypatch.setattr(st, 'get_conn', _conn)
    return path


def test_defaults_are_all_enabled(tmp_db):
    """空库时全部开关应为开——新装机器不该因为没有这张表就静默停推。"""
    flags = st.get_notify_flags()
    assert set(flags) == set(st.NOTIFY_FLAGS)
    assert all(f['enabled'] for f in flags.values())


def test_set_and_get_round_trip(tmp_db):
    st.set_notify_flag('notify.deep_grid', False)
    assert st.notify_enabled('notify.deep_grid') is False
    st.set_notify_flag('notify.deep_grid', True)
    assert st.notify_enabled('notify.deep_grid') is True


def test_toggling_one_flag_does_not_affect_others(tmp_db):
    st.set_notify_flag('notify.allocation', False)
    assert st.notify_enabled('notify.allocation') is False
    for k in st.NOTIFY_FLAGS:
        if k != 'notify.allocation':
            assert st.notify_enabled(k) is True


def test_unknown_key_rejected_on_write(tmp_db):
    """未知 key 必须抛错，不能静默写入——静默会让人以为开关已生效。"""
    with pytest.raises(KeyError):
        st.set_notify_flag('notify.bogus', False)


def test_unknown_key_defaults_to_enabled_on_read(tmp_db):
    """未登记的键按开处理：宁可多推，也不要静默漏推。"""
    assert st.notify_enabled('notify.not_registered') is True


def test_malformed_value_falls_back_to_default(tmp_db):
    st.init_settings_table()
    conn = st.get_conn()
    conn.execute("INSERT INTO app_settings (key, value) VALUES (?, ?)",
                 ('notify.deep_grid', 'maybe'))
    conn.commit()
    conn.close()
    # 值非法 → 回落默认（开），而不是当成关
    assert st.get_bool('notify.deep_grid', default=True) is True
    assert st.get_bool('notify.deep_grid', default=False) is False


def test_db_failure_falls_back_to_default(monkeypatch):
    """连库失败时按默认值处理并记日志，绝不静默返回 False。"""
    def _boom():
        raise sqlite3.OperationalError('unable to open database file')

    monkeypatch.setattr(st, 'get_conn', _boom)
    assert st.get_bool('notify.deep_grid', default=True) is True
    assert st.notify_enabled('notify.allocation') is True


@pytest.mark.parametrize('raw,expected', [
    ('1', True), ('true', True), ('ON', True), ('yes', True),
    ('0', False), ('false', False), ('Off', False), ('no', False),
])
def test_accepts_common_boolean_spellings(tmp_db, raw, expected):
    st.init_settings_table()
    conn = st.get_conn()
    conn.execute("INSERT INTO app_settings (key, value) VALUES (?, ?)", ('notify.deep_grid', raw))
    conn.commit()
    conn.close()
    assert st.get_bool('notify.deep_grid') is expected
