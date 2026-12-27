from fastapi import APIRouter, HTTPException

from server.services.portfolio import get_portfolio_snapshot, get_account_history

router = APIRouter()


@router.get("/snapshot")
def snapshot():
    try:
        return get_portfolio_snapshot()
    except Exception:
        raise HTTPException(status_code=502, detail="无法连接 IB TWS，请确认 TWS 或 IB Gateway 已启动并完成登录")


@router.get("/history")
def history(days: int = 90):
    """实盘净值 / 回撤时序（读快照库，TWS 离线也可用）。"""
    return get_account_history(days)
