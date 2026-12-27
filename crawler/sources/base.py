from abc import ABC, abstractmethod
from typing import Optional

import pandas as pd


class BaseSource(ABC):
    @abstractmethod
    def download(self, ticker: str, interval: str = '1d',
                 start: Optional[str] = None, end: Optional[str] = None) -> Optional[pd.DataFrame]:
        """
        下载 OHLCV 数据。
        返回 DataFrame：列为 open/high/low/close/adj_close/volume，
        index 为字符串时间戳（日线 YYYY-MM-DD，分钟线 YYYY-MM-DD HH:MM:SS）。
        失败时返回 None。
        """
