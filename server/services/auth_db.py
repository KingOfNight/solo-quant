"""用户与会话数据层（server 自有，独立于行情库 quant.db）。

存储于 server/app.db，与 crawler 的行情库物理隔离——用户数据不应混入
按"幂等公开行情"逻辑做备份/跨机合并的 quant.db。
"""
import os
import sqlite3
from typing import Optional

# server/ 目录下的应用库；与 crawler/db/quant.db 分开
APP_DB_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'app.db')


def get_conn():
    return sqlite3.connect(APP_DB_PATH)


def init_auth_tables():
    """创建鉴权相关表：users（账号）、sessions（登录会话）。幂等。"""
    with get_conn() as conn:
        conn.execute('''
            CREATE TABLE IF NOT EXISTS users (
                username      TEXT PRIMARY KEY,
                password_hash TEXT NOT NULL,
                salt          TEXT NOT NULL,
                created_at    TEXT DEFAULT (datetime('now'))
            )
        ''')
        conn.execute('''
            CREATE TABLE IF NOT EXISTS sessions (
                token      TEXT PRIMARY KEY,
                username   TEXT NOT NULL,
                created_at TEXT DEFAULT (datetime('now')),
                expires_at TEXT NOT NULL
            )
        ''')
        conn.execute('CREATE INDEX IF NOT EXISTS idx_sessions_username ON sessions(username)')
        conn.commit()


# ── 用户 ──────────────────────────────────────────────────

def count_users() -> int:
    with get_conn() as conn:
        return conn.execute('SELECT COUNT(*) FROM users').fetchone()[0]


def get_user(username: str) -> Optional[dict]:
    with get_conn() as conn:
        row = conn.execute(
            'SELECT username, password_hash, salt, created_at FROM users WHERE username = ?',
            (username,),
        ).fetchone()
    if not row:
        return None
    return {'username': row[0], 'password_hash': row[1], 'salt': row[2], 'created_at': row[3]}


def create_user(username: str, password_hash: str, salt: str) -> None:
    """创建用户；用户名已存在时抛 sqlite3.IntegrityError。"""
    with get_conn() as conn:
        conn.execute(
            'INSERT INTO users (username, password_hash, salt) VALUES (?, ?, ?)',
            (username, password_hash, salt),
        )
        conn.commit()


def update_password(username: str, password_hash: str, salt: str) -> bool:
    """改写用户口令（忘记密码重置用）。返回是否命中用户。"""
    with get_conn() as conn:
        cur = conn.execute(
            'UPDATE users SET password_hash = ?, salt = ? WHERE username = ?',
            (password_hash, salt, username),
        )
        conn.commit()
        return cur.rowcount > 0


def delete_sessions_for_user(username: str) -> int:
    """清掉某用户的全部会话——改密后必须调用：若账号已被盗，重置要能踢掉
    攻击者已持有的 token，否则改了密码旧会话仍然有效。"""
    with get_conn() as conn:
        cur = conn.execute('DELETE FROM sessions WHERE username = ?', (username,))
        conn.commit()
        return cur.rowcount


# ── 会话 ──────────────────────────────────────────────────

def create_session(token: str, username: str, expires_at: str) -> None:
    with get_conn() as conn:
        conn.execute(
            'INSERT INTO sessions (token, username, expires_at) VALUES (?, ?, ?)',
            (token, username, expires_at),
        )
        conn.commit()


def get_session(token: str) -> Optional[dict]:
    """返回未过期的会话 {token, username, expires_at}；无效或过期返回 None。"""
    if not token:
        return None
    with get_conn() as conn:
        row = conn.execute(
            "SELECT token, username, expires_at FROM sessions "
            "WHERE token = ? AND expires_at > datetime('now')",
            (token,),
        ).fetchone()
    if not row:
        return None
    return {'token': row[0], 'username': row[1], 'expires_at': row[2]}


def delete_session(token: str) -> None:
    with get_conn() as conn:
        conn.execute('DELETE FROM sessions WHERE token = ?', (token,))
        conn.commit()


def delete_expired_sessions() -> int:
    with get_conn() as conn:
        cur = conn.execute("DELETE FROM sessions WHERE expires_at <= datetime('now')")
        conn.commit()
        return cur.rowcount
