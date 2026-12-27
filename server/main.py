import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from server.config import CORS_ORIGINS, PROJECT_ROOT, API_TOKEN
from server.routers import (data, ib, portfolio, strategy_mgmt, auth, walkforward,
                            settings, signals, activations)

app = FastAPI(title="量化交易平台 API", version="2.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_methods=["GET", "POST", "DELETE"],
    allow_headers=["*"],
)


_API_TOKEN = API_TOKEN
if not _API_TOKEN:
    import logging
    logging.getLogger(__name__).warning(
        "QUANT_API_TOKEN 未设置 —— /api/* 鉴权已关闭（仅适用本机开发）。"
    )

# 无需鉴权即可访问的端点（登录/注册/忘记密码本身——用户此时尚未登录）
_PUBLIC_PATHS = {"/api/auth/login", "/api/auth/register", "/api/auth/reset-password"}


def _is_authorized(token: str) -> bool:
    """会话 token（DB）或直连 token（QUANT_API_TOKEN，向后兼容）任一通过即可。"""
    if _API_TOKEN and token == _API_TOKEN:
        return True
    if token:
        from server.services.auth_db import get_session
        if get_session(token) is not None:
            return True
    return False


@app.middleware("http")
async def auth_middleware(request: Request, call_next):
    path = request.url.path
    if not path.startswith("/api/"):
        return await call_next(request)
    if request.method == "OPTIONS":
        return await call_next(request)
    if path in _PUBLIC_PATHS:
        return await call_next(request)
    if not _API_TOKEN:
        return await call_next(request)  # 开发模式：未配置 token，鉴权关闭
    if _is_authorized(request.headers.get("X-API-Token", "")):
        return await call_next(request)
    return JSONResponse(status_code=401, content={"error": "Unauthorized"})


@app.get("/api/auth/check")
def auth_check():
    return {"ok": True}

app.include_router(auth.router, prefix="/api/auth", tags=["auth"])
app.include_router(strategy_mgmt.router, prefix="/api")
app.include_router(data.router, prefix="/api/data")
app.include_router(ib.router, prefix="/api/ib")
app.include_router(portfolio.router, prefix="/api/portfolio", tags=["portfolio"])
app.include_router(walkforward.router, prefix="/api/walkforward", tags=["walkforward"])
app.include_router(settings.router, prefix="/api/settings", tags=["settings"])
app.include_router(signals.router, prefix="/api/signals", tags=["signals"])
app.include_router(activations.router, prefix="/api/activations", tags=["activations"])

_WEB_DIST = os.path.join(PROJECT_ROOT, "web", "dist")
if os.path.isdir(_WEB_DIST):
    app.mount("/", StaticFiles(directory=_WEB_DIST, html=True), name="web")


@app.on_event("startup")
def startup():
    from crawler.db.database import init_db, init_strategy_tables
    from server.services.auth_db import init_auth_tables
    from server.services.walkforward_db import init_walkforward_table
    from server.services.snapshots_db import init_snapshot_tables
    from server.config import IB_CONFIG
    import logging
    logging.getLogger(__name__).info('IB 连接配置：%s', IB_CONFIG.describe())
    init_db()
    init_strategy_tables()
    init_auth_tables()
    init_walkforward_table()
    init_snapshot_tables()

    # 初始扫描策略目录
    from server.config import PROJECT_ROOT
    from server.services.strategy_scanner import scan_strategies
    from server.services.strategy_db import upsert_strategy
    strategies = scan_strategies(
        os.path.join("em-backtrader", "backtests"),
        project_root=PROJECT_ROOT,
    )
    for s in strategies:
        upsert_strategy(
            strategy_id=s.strategy_id,
            name=s.name,
            script_path=s.script_path,
            params_schema=s.params_schema,
        )


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    return JSONResponse(status_code=500, content={"error": "服务器内部错误"})
