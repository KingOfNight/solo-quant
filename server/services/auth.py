"""鉴权服务：密码哈希（pbkdf2，stdlib，无新依赖）+ 会话 token 生成/校验。"""
import hashlib
import hmac
import secrets
from datetime import datetime, timedelta

_PBKDF2_ROUNDS = 200_000
_PBKDF2_ALGO = 'sha256'
SESSION_TTL_DAYS = 30


def hash_password(password: str) -> tuple:
    """返回 (hash_hex, salt_hex)。每次随机盐。"""
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac(_PBKDF2_ALGO, password.encode('utf-8'), salt, _PBKDF2_ROUNDS)
    return dk.hex(), salt.hex()


def verify_password(password: str, password_hash: str, salt: str) -> bool:
    """常数时间比对，防计时攻击。"""
    try:
        salt_bytes = bytes.fromhex(salt)
    except ValueError:
        return False
    dk = hashlib.pbkdf2_hmac(_PBKDF2_ALGO, password.encode('utf-8'), salt_bytes, _PBKDF2_ROUNDS)
    return hmac.compare_digest(dk.hex(), password_hash)


def new_session_token() -> str:
    return secrets.token_urlsafe(32)


def session_expiry() -> str:
    """会话过期时间字符串（UTC，与 SQLite datetime('now') 同基准）。"""
    return (datetime.utcnow() + timedelta(days=SESSION_TTL_DAYS)).strftime('%Y-%m-%d %H:%M:%S')
