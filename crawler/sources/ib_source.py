from typing import Optional

import pandas as pd

from crawler.sources.base import BaseSource
from crawler.common.logger import get_logger
from ib_connect.client import IB_INTERVAL_SPEC, get_client, make_contract
from ib_connect.config import load_ib_config

logger = get_logger(__name__)


class IBSource(BaseSource):
    """IB TWS 数据源：通过 TWS socket API 拉取历史 K 线。

    支持任意范围下载：`start`/`end` 超过 IB 单次 duration 上限时，由
    `IBClient.get_historical_bars_range()` 自动分段、去重、拼接。

    连接参数来源：构造参数 > 环境变量 / ib_connect/config.json。
    """

    def __init__(self, host: Optional[str] = None, port: Optional[int] = None,
                 client_id: Optional[int] = None):
        cfg = load_ib_config(host=host, port=port, client_id=client_id)
        self.host = cfg.host
        self.port = cfg.port
        self.client_id = cfg.client_id

    def download(self, ticker: str, interval: str = '1d',
                 start: Optional[str] = None, end: Optional[str] = None) -> Optional[pd.DataFrame]:
        if interval not in IB_INTERVAL_SPEC:
            logger.error('IBSource: 不支持的 interval=%s，可选：%s', interval, list(IB_INTERVAL_SPEC))
            return None

        try:
            client = get_client(host=self.host, port=self.port, client_id=self.client_id)
        except Exception as e:
            logger.warning('IBSource: 无法连接 TWS（%s）', e)
            return None

        contract = make_contract(ticker)

        try:
            df = client.get_historical_bars_range(contract, interval=interval,
                                                  start=start, end=end)
        except Exception as e:
            logger.exception('IBSource: 请求历史数据失败（%s）：%s', ticker, e)
            return None

        if df is None or df.empty:
            return None

        fmt = '%Y-%m-%d' if interval == '1d' else '%Y-%m-%d %H:%M:%S'
        df = df.rename(columns={'date': 'datetime'})
        try:
            df['datetime'] = pd.to_datetime(df['datetime']).dt.strftime(fmt)
        except Exception:
            pass  # 已是字符串格式
        df['adj_close'] = df['close']  # IB 不提供复权价，用 close 代替
        df = df.set_index('datetime')
        return df[['open', 'high', 'low', 'close', 'adj_close', 'volume']]
