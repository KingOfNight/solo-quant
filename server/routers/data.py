from typing import List, Optional

from fastapi import APIRouter

from server.services.data import get_tickers, get_prices, get_latest, get_health

router = APIRouter()


@router.get("/tickers", response_model=List[str])
def list_tickers():
    return get_tickers()


@router.get("/prices")
def list_prices(ticker: str, start: Optional[str] = None, end: Optional[str] = None, interval: str = '1d'):
    return get_prices(ticker, start, end, interval=interval)


@router.get("/latest")
def latest_date(ticker: str):
    return {"latest": get_latest(ticker)}


@router.get("/health")
def data_health():
    return get_health()
