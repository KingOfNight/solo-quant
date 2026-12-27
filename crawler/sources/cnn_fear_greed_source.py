"""CNN Fear & Greed Index 数据源。

端点：https://production.dataviz.cnn.io/index/fearandgreed/graphdata/{start_date}
返回 JSON 中 `fear_and_greed_historical.data` 为 [{x: epoch_ms, y: score, rating: str}, ...]。

CNN 对非浏览器 UA 会返回 418/403，必须伪装 User-Agent。
"""
import time
from typing import Optional

import pandas as pd
import requests

from crawler.sources.base import BaseSource
from crawler.common.logger import get_logger

logger = get_logger(__name__)

_ENDPOINT = 'https://production.dataviz.cnn.io/index/fearandgreed/graphdata'
_DEFAULT_HEADERS = {
    'User-Agent': (
        'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 '
        '(KHTML, like Gecko) Chrome/124.0 Safari/537.36'
    ),
    'Accept': 'application/json, text/plain, */*',
    'Referer': 'https://www.cnn.com/',
}


class CNNFearGreedSource(BaseSource):
    """抓取 CNN Fear & Greed Index 的历史分值。

    `download()` 签名保持 BaseSource 契约，但语义与股票源不同：
    - `ticker`、`interval` 仅用于工厂一致性，不参与请求构造（interval 必须是 '1d'）。
    - 返回 DataFrame 列为 [value, category]，index 为 'YYYY-MM-DD' 字符串。
    - 由 scheduler 按 indicator 分派到 market_sentiment 表，而非 ohlcv 路径。
    """

    def __init__(self, timeout: int = 15, max_retry: int = 3):
        self.timeout = timeout
        self.max_retry = max_retry

    def download(self, ticker: str = 'CNN_FEAR_GREED', interval: str = '1d',
                 start: Optional[str] = None, end: Optional[str] = None) -> Optional[pd.DataFrame]:
        if interval != '1d':
            logger.error('CNNFearGreedSource 仅支持 interval=1d，收到 %s', interval)
            return None

        # 候选 URL：优先带 start 的历史路径，若全部失败则回退默认路径（约 1 年）
        urls = [f'{_ENDPOINT}/{start}', _ENDPOINT] if start else [_ENDPOINT]

        payload = None
        for url in urls:
            last_error = None
            for attempt in range(1, self.max_retry + 1):
                try:
                    resp = requests.get(url, headers=_DEFAULT_HEADERS, timeout=self.timeout)
                    resp.raise_for_status()
                    payload = resp.json()
                    break
                except Exception as e:
                    last_error = e
                    logger.warning('CNN F&G 第 %d 次请求失败（%s）：%s', attempt, url, e)
                    if attempt < self.max_retry:
                        time.sleep(2)
            if payload is not None:
                break
            logger.warning('CNN F&G 放弃 %s，尝试下一个 URL', url)

        if payload is None:
            logger.error('CNN F&G 下载失败，所有候选 URL 均失败。最后错误：%s', last_error)
            return None

        historical = (payload.get('fear_and_greed_historical') or {}).get('data') or []
        if not historical:
            logger.warning('CNN F&G 返回 historical 为空')
            return None

        rows = []
        for item in historical:
            ts_ms = item.get('x')
            value = item.get('y')
            rating = item.get('rating')
            if ts_ms is None or value is None:
                continue
            date_str = pd.to_datetime(ts_ms, unit='ms', utc=True).tz_convert('America/New_York').strftime('%Y-%m-%d')
            rows.append({'datetime': date_str, 'value': float(value), 'category': rating or ''})

        if not rows:
            return None

        df = pd.DataFrame(rows).drop_duplicates(subset='datetime', keep='last')
        df = df.set_index('datetime').sort_index()

        if end:
            df = df[df.index <= end]

        return df if not df.empty else None
