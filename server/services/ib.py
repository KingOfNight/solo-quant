from typing import Any, List

from ib_connect.client import IBClient, get_client, peek_client
from server.config import IB_CONFIG

import logging

logger = logging.getLogger(__name__)


def _get_client() -> IBClient:
    return get_client(host=IB_CONFIG.host, port=IB_CONFIG.port,
                      client_id=IB_CONFIG.client_id)


def get_accounts() -> List[Any]:
    client = _get_client()
    return client.get_accounts()


def get_positions(account_id: str) -> List[Any]:
    client = _get_client()
    return client.get_positions(account_id)


def get_open_orders() -> List[Any]:
    client = _get_client()
    return client.get_open_orders()


def get_executions(symbol: str = None) -> List[Any]:
    client = _get_client()
    return client.get_executions(symbol=symbol)


def get_bars(symbol: str, interval: str = '1d', duration: str = '1 Y') -> List[dict]:
    """获取历史 K 线。interval: 1d/1h/30m/15m/5m/1m"""
    from ib_connect.client import BAR_SIZE_MAP, make_contract
    client = _get_client()
    bar_size = BAR_SIZE_MAP.get(interval, '1 day')
    contract = make_contract(symbol)
    df = client.get_historical_bars(contract, duration=duration, bar_size=bar_size)
    if df is None or df.empty:
        return []
    return df.to_dict(orient='records')


def check_health() -> dict:
    """返回与 backend-api spec 兼容的健康检查格式。
    不强制创建新连接 — 只检查现有连接的状态。
    """
    instance = peek_client(IB_CONFIG.host, IB_CONFIG.port, IB_CONFIG.client_id)

    if instance is not None and instance.isConnected():
        return {
            'running': True,
            'authenticated': True,
            'connected': True,
            'competing': False,
            'message': '',
        }
    return {
        'running': False,
        'authenticated': False,
        'connected': False,
        'competing': False,
        'message': 'IB TWS 未连接',
    }
