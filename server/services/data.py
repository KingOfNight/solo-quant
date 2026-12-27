import sys
import os
from typing import List, Optional

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from crawler.db.database import init_db, query_prices as _query_prices, get_all_tickers as _get_all_tickers, get_latest_date as _get_latest_date

init_db()


def get_tickers() -> List[str]:
    return _get_all_tickers()


def get_prices(ticker: str, start: Optional[str] = None, end: Optional[str] = None,
               interval: str = '1d') -> List[dict]:
    df = _query_prices(ticker, start, end, interval=interval)
    if df.empty:
        return []
    df = df.reset_index()
    df["datetime"] = df["datetime"].astype(str)
    cols = ["datetime", "open", "high", "low", "close", "volume", "buy_volume", "sell_volume"]
    records = df[cols].to_dict("records")
    return records


def get_latest(ticker: str) -> Optional[str]:
    return _get_latest_date(ticker, interval="1d")


def get_health() -> List[dict]:
    """每 (ticker, interval) 的新鲜度 / 缺口状态。"""
    from crawler.core.data_health import check_health
    return check_health()
