"""忘记密码重置——鉴权是安全敏感面，逐条守住。

本平台无邮箱/SMTP，重置凭**邀请码**（准入密钥）。因此最要紧的两件事：
邀请码必须真的拦住人，以及重置后旧会话必须失效（账号被盗时才踢得掉攻击者）。

测服务层 + 路由函数，不起 HTTP 服务——安全逻辑都在这两层。
"""
import os
import sys
import tempfile

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


@pytest.fixture()
def db(monkeypatch):
    """每个用例一个独立的临时 app.db——绝不碰真实用户库（含真实凭据）。"""
    from server.services import auth_db
    fd, path = tempfile.mkstemp(suffix='.db')
    os.close(fd)
    monkeypatch.setattr(auth_db, 'APP_DB_PATH', path)
    auth_db.init_auth_tables()
    yield auth_db
    os.unlink(path)


@pytest.fixture()
def user(db):
    """建一个已知口令的用户。"""
    from server.services.auth import hash_password
    h, s = hash_password('oldpass123')
    db.create_user('alice', h, s)
    return 'alice'


# ── 数据层 ──────────────────────────────────────────────────

def test_update_password_changes_credentials(db, user):
    from server.services.auth import hash_password, verify_password
    h, s = hash_password('newpass456')
    assert db.update_password(user, h, s) is True

    u = db.get_user(user)
    assert verify_password('newpass456', u['password_hash'], u['salt'])
    assert not verify_password('oldpass123', u['password_hash'], u['salt'])


def test_update_password_unknown_user_returns_false(db):
    assert db.update_password('nobody', 'h', 's') is False


def test_reset_salt_is_rotated(db, user):
    """新口令必须换盐——沿用旧盐会让同口令产生同哈希，削弱防彩虹表。"""
    from server.services.auth import hash_password
    before = db.get_user(user)['salt']
    h, s = hash_password('newpass456')
    db.update_password(user, h, s)
    assert db.get_user(user)['salt'] != before


def test_delete_sessions_for_user_only_targets_that_user(db, user):
    from server.services.auth import session_expiry
    from server.services.auth import hash_password
    h, s = hash_password('x123456')
    db.create_user('bob', h, s)
    db.create_session('tok-alice-1', 'alice', session_expiry())
    db.create_session('tok-alice-2', 'alice', session_expiry())
    db.create_session('tok-bob', 'bob', session_expiry())

    assert db.delete_sessions_for_user('alice') == 2
    assert db.get_session('tok-alice-1') is None
    assert db.get_session('tok-bob') is not None      # 别人的会话不受影响


# ── 路由层：邀请码是唯一的门 ────────────────────────────────

def _reset(username, invite, new_password):
    from server.routers.auth import ResetReq, reset_password
    return reset_password(ResetReq(username=username, invite_code=invite,
                                   new_password=new_password))


def test_wrong_invite_code_rejected(db, user, monkeypatch):
    """邀请码错误必须 403——这是重置的唯一门禁。"""
    from fastapi import HTTPException
    from server.routers import auth as auth_router
    monkeypatch.setattr(auth_router, 'INVITE_CODE', 'SECRET')
    with pytest.raises(HTTPException) as e:
        _reset('alice', 'WRONG', 'newpass456')
    assert e.value.status_code == 403


def test_wrong_invite_does_not_change_password(db, user, monkeypatch):
    """校验失败时口令必须原封不动——不能先改再校验。"""
    from fastapi import HTTPException
    from server.routers import auth as auth_router
    from server.services.auth import verify_password
    monkeypatch.setattr(auth_router, 'INVITE_CODE', 'SECRET')
    with pytest.raises(HTTPException):
        _reset('alice', 'WRONG', 'newpass456')
    u = db.get_user('alice')
    assert verify_password('oldpass123', u['password_hash'], u['salt'])


def test_correct_invite_resets_and_issues_session(db, user, monkeypatch):
    from server.routers import auth as auth_router
    from server.services.auth import verify_password
    monkeypatch.setattr(auth_router, 'INVITE_CODE', 'SECRET')
    out = _reset('alice', 'SECRET', 'newpass456')

    assert out['username'] == 'alice' and out['token']
    u = db.get_user('alice')
    assert verify_password('newpass456', u['password_hash'], u['salt'])
    assert db.get_session(out['token']) is not None       # 新会话可用


def test_reset_invalidates_old_sessions(db, user, monkeypatch):
    """**最关键**：账号被盗时，改密要能让攻击者已持有的 token 立刻失效。"""
    from server.routers import auth as auth_router
    from server.services.auth import session_expiry
    monkeypatch.setattr(auth_router, 'INVITE_CODE', 'SECRET')
    db.create_session('stolen-token', 'alice', session_expiry())

    out = _reset('alice', 'SECRET', 'newpass456')

    assert db.get_session('stolen-token') is None          # 旧 token 失效
    assert db.get_session(out['token']) is not None        # 新 token 有效


def test_unknown_user_404(db, monkeypatch):
    from fastapi import HTTPException
    from server.routers import auth as auth_router
    monkeypatch.setattr(auth_router, 'INVITE_CODE', 'SECRET')
    with pytest.raises(HTTPException) as e:
        _reset('ghost', 'SECRET', 'newpass456')
    assert e.value.status_code == 404


def test_short_password_rejected_by_schema(db, user):
    """新口令长度下限与注册一致（≥6），由 schema 拦住。"""
    from pydantic import ValidationError
    from server.routers.auth import ResetReq
    with pytest.raises(ValidationError):
        ResetReq(username='alice', invite_code='x', new_password='123')


def test_username_is_trimmed(db, user, monkeypatch):
    from server.routers import auth as auth_router
    monkeypatch.setattr(auth_router, 'INVITE_CODE', 'SECRET')
    out = _reset('  alice  ', 'SECRET', 'newpass456')
    assert out['username'] == 'alice'


# ── 端点必须是公开的（用户此时登录不了）──────────────────────

def test_reset_endpoint_is_public():
    """忘记密码的人拿不到有效 token，端点若需鉴权则永远无法使用。"""
    from server.main import _PUBLIC_PATHS
    assert '/api/auth/reset-password' in _PUBLIC_PATHS
