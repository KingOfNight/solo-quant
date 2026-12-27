from typing import Dict, List, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from server.services.walkforward import start_walkforward, get_job, list_jobs

router = APIRouter()


class WalkforwardRequest(BaseModel):
    strategy_id: str
    ticker: str
    grid: Optional[Dict[str, List[float]]] = None
    cash: float = 100_000.0
    commission: float = 0.001


@router.post("")
def run_walkforward(req: WalkforwardRequest):
    try:
        job_id = start_walkforward(req.strategy_id, req.ticker, req.grid, req.cash, req.commission)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    return {"id": job_id, "status": "running"}


@router.get("")
def list_walkforward(strategy_id: Optional[str] = None):
    return list_jobs(strategy_id)


@router.get("/{job_id}")
def get_walkforward(job_id: int):
    job = get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="walk-forward 任务不存在")
    return job
