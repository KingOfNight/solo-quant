"""Alpaca News API 数据源。

API 文档：https://docs.alpaca.markets/reference/news-3

Auth：环境变量
    ALPACA_API_KEY_ID  (or ALPACA_KEY_ID)
    ALPACA_API_SECRET  (or ALPACA_SECRET)

返回的每条新闻包含 id、headline、summary、symbols、created_at 等字段。
本模块在拉取后用 VADER 对 headline + summary 打分，存入 news_articles 表。
"""
import datetime
import json
import os
import time
from typing import List, Optional

import requests

from crawler.common.logger import get_logger
from crawler.common.sentiment import score

logger = get_logger(__name__)

NEWS_URL = 'https://data.alpaca.markets/v1beta1/news'
SOURCE_NAME = 'alpaca'


def _get_credentials() -> Optional[tuple]:
    key = os.environ.get('ALPACA_API_KEY_ID') or os.environ.get('ALPACA_KEY_ID')
    secret = os.environ.get('ALPACA_API_SECRET') or os.environ.get('ALPACA_SECRET')
    if not key or not secret:
        return None
    return key, secret


class AlpacaNewsSource:
    def __init__(self, key: Optional[str] = None, secret: Optional[str] = None):
        if key and secret:
            self.key, self.secret = key, secret
        else:
            creds = _get_credentials()
            if not creds:
                raise RuntimeError(
                    'Alpaca 凭据缺失。请设置环境变量 '
                    'ALPACA_API_KEY_ID + ALPACA_API_SECRET'
                )
            self.key, self.secret = creds

    def _headers(self) -> dict:
        return {
            'APCA-API-KEY-ID': self.key,
            'APCA-API-SECRET-KEY': self.secret,
        }

    def fetch(self, symbols: List[str], start: Optional[str] = None,
              end: Optional[str] = None, limit_per_page: int = 50) -> List[dict]:
        """拉取一段时间内多个标的的新闻。返回打分后的 dict 列表（待入库）。

        - symbols: 标的列表，会拼成 comma-separated
        - start/end: ISO8601 字符串（'YYYY-MM-DDTHH:MM:SSZ'），不传则取最近一段
        - limit_per_page: 每页大小（Alpaca 上限 50）
        """
        all_articles: List[dict] = []
        page_token: Optional[str] = None

        while True:
            params = {
                'symbols': ','.join(symbols),
                'limit': str(limit_per_page),
                'sort': 'asc',
                'include_content': 'true',
            }
            if start:
                params['start'] = start
            if end:
                params['end'] = end
            if page_token:
                params['page_token'] = page_token

            try:
                resp = requests.get(NEWS_URL, headers=self._headers(),
                                     params=params, timeout=30)
            except Exception as e:
                logger.error('Alpaca 请求异常：%s', e)
                break

            if resp.status_code == 429:
                logger.warning('Alpaca 429 限流，等待 30s 后重试')
                time.sleep(30)
                continue
            if resp.status_code != 200:
                logger.error('Alpaca HTTP %s：%s', resp.status_code, resp.text[:200])
                break

            data = resp.json()
            news = data.get('news', [])
            for n in news:
                all_articles.append(self._format(n))

            page_token = data.get('next_page_token')
            if not page_token:
                break

        return all_articles

    @staticmethod
    def _format(item: dict) -> dict:
        text = ' '.join(filter(None, [item.get('headline'), item.get('summary')]))
        s = score(text)
        return {
            'article_id': str(item.get('id')),
            'created_at': item.get('created_at') or item.get('updated_at'),
            'source': SOURCE_NAME,
            'headline': item.get('headline'),
            'summary': item.get('summary'),
            'url': item.get('url'),
            'symbols': json.dumps(item.get('symbols', [])),
            'sentiment_compound': s['compound'],
            'sentiment_pos': s['pos'],
            'sentiment_neg': s['neg'],
            'sentiment_neu': s['neu'],
        }


def fetch_and_store(symbols: List[str], start: Optional[str] = None,
                     end: Optional[str] = None) -> int:
    """便捷封装：拉取并入库，返回新增条数。"""
    from crawler.db.database import init_news_table, insert_news, get_latest_news_time

    init_news_table()

    if start is None:
        latest = get_latest_news_time(SOURCE_NAME)
        if latest:
            start = latest
        else:
            start = (datetime.datetime.utcnow() - datetime.timedelta(days=30)).isoformat() + 'Z'

    src = AlpacaNewsSource()
    articles = src.fetch(symbols, start=start, end=end)
    return insert_news(articles)
