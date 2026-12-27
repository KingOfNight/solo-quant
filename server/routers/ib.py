from fastapi import APIRouter, HTTPException, Query
from typing import Optional

from server.services.ib import (
    get_accounts,
    get_positions,
    check_health,
    get_open_orders,
    get_executions,
    get_bars,
)

router = APIRouter()


@router.get("/health")
def gateway_health():
    return check_health()


@router.get("/accounts")
def list_accounts():
    try:
        return get_accounts()
    except Exception:
        raise HTTPException(status_code=502, detail="无法连接 IB TWS，请确认 TWS 已启动并完成登录")


@router.get("/positions")
def list_positions(account_id: str):
    try:
        return get_positions(account_id)
    except Exception:
        raise HTTPException(status_code=502, detail="获取持仓失败，请确认 IB TWS 连接正常")


@router.get("/orders")
def list_open_orders():
    try:
        return get_open_orders()
    except Exception:
        raise HTTPException(status_code=502, detail="获取挂单失败，请确认 IB TWS 连接正常")


@router.get("/executions")
def list_executions(symbol: Optional[str] = None):
    try:
        return get_executions(symbol=symbol)
    except Exception:
        raise HTTPException(status_code=502, detail="获取成交明细失败，请确认 IB TWS 连接正常")


@router.get("/bars")
def list_bars(
    symbol: str,
    interval: str = Query(default="1d", regex="^(1d|1h|30m|15m|5m|1m)$"),
    duration: str = "1 Y",
):
    try:
        return get_bars(symbol=symbol, interval=interval, duration=duration)
    except Exception:
        raise HTTPException(status_code=502, detail="获取 K 线失败，请确认 IB TWS 连接正常")
