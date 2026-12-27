"""登录 / 注册 / 登出 / 当前用户。

- 注册需邀请码（= QUANT_API_TOKEN）；未配置 token 时（开发）免邀请码
- 登录成功下发会话 token，前端存储后随 X-API-Token 头携带
- 用户名密码校验通过 pbkdf2 + 常数时间比对
"""
import secrets
import sqlite3

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from server.config import API_TOKEN, INVITE_CODE
from server.services.auth import (
    hash_password, verify_password, new_session_token, session_expiry,
)
from server.services.auth_db import (
    get_user, create_user, update_password, create_session, get_session,
    delete_session, delete_sessions_for_user, delete_expired_sessions,
)


def _check_invite(code: str) -> None:
    """校验邀请码（准入密钥）。未配置邀请码时（开发）放行。常数时间比对。"""
    if INVITE_CODE and not secrets.compare_digest(code.strip(), INVITE_CODE):
        raise HTTPException(status_code=403, detail="邀请码不正确")

router = APIRouter()


class RegisterReq(BaseModel):
    username: str = Field(min_length=3, max_length=32)
    password: str = Field(min_length=6, max_length=128)
    invite_code: str = ''


class LoginReq(BaseModel):
    username: str
    password: str


class ResetReq(BaseModel):
    username: str
    invite_code: str = ''
    new_password: str = Field(min_length=6, max_length=128)


@router.post("/register")
def register(body: RegisterReq):
    # 邀请码校验：配置了邀请码才要求；未配置（开发）则放行
    _check_invite(body.invite_code)

    username = body.username.strip()
    if not username.isascii() or not all(c.isalnum() or c in '_-' for c in username):
        raise HTTPException(status_code=400, detail="用户名只能用字母/数字/下划线/连字符")

    pw_hash, salt = hash_password(body.password)
    try:
        create_user(username, pw_hash, salt)
    except sqlite3.IntegrityError:
        raise HTTPException(status_code=409, detail="用户名已存在")

    # 注册后直接发会话，免去再登录一次
    token = new_session_token()
    create_session(token, username, session_expiry())
    return {"token": token, "username": username}


@router.post("/login")
def login(body: LoginReq):
    user = get_user(body.username.strip())
    if not user or not verify_password(body.password, user['password_hash'], user['salt']):
        raise HTTPException(status_code=401, detail="用户名或密码错误")

    delete_expired_sessions()  # 顺手清理过期会话
    token = new_session_token()
    create_session(token, user['username'], session_expiry())
    return {"token": token, "username": user['username']}


@router.post("/reset-password")
def reset_password(body: ResetReq):
    """忘记密码重置：凭邀请码（准入密钥）为已有账号设新密码。

    本平台无邮箱/SMTP，邀请码即准入凭证——能注册者即可重置。适配受信任的小型
    用户群；生产环境务必配置 QUANT_INVITE_CODE，否则重置不设门槛（等同开发模式
    鉴权关闭）。

    重置后**踢掉该用户全部旧会话**再下发新会话：若账号已被盗，改密要能让攻击者
    已持有的 token 立即失效。
    """
    _check_invite(body.invite_code)

    username = body.username.strip()
    if not get_user(username):
        raise HTTPException(status_code=404, detail="用户名不存在")

    pw_hash, salt = hash_password(body.new_password)
    update_password(username, pw_hash, salt)
    delete_sessions_for_user(username)  # 使所有旧 token 失效

    token = new_session_token()
    create_session(token, username, session_expiry())
    return {"token": token, "username": username}


@router.post("/logout")
def logout(request: Request):
    token = request.headers.get("X-API-Token", "")
    if token:
        delete_session(token)
    return {"ok": True}


@router.get("/me")
def me(request: Request):
    token = request.headers.get("X-API-Token", "")
    sess = get_session(token)
    if sess:
        return {"username": sess['username'], "auth": "session"}
    # 兼容：用直连 token（QUANT_API_TOKEN）访问时无具体用户名
    if API_TOKEN and token == API_TOKEN:
        return {"username": "token", "auth": "token"}
    raise HTTPException(status_code=401, detail="Unauthorized")
