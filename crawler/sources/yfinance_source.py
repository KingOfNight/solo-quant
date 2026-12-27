import datetime
import time
from typing import List, Optional, Tuple
from zoneinfo import ZoneInfo

import pandas as pd
import yfinance as yf

from crawler.sources.base import BaseSource
from crawler.common.logger import get_logger

logger = get_logger(__name__)

#: Yahoo 分时数据的硬限制：(单次请求最大跨度, 起点最早在几天前)，单位天，None＝不限。
#: **越界不会被截断，而是整个请求被拒、返回空**，和"没有新数据"长得一样。1m 曾因此永久断更：
#: 停机超过 8 天后，增量起点停在旧日期，跨度只增不减，之后每一轮都被拒。
#: 2026-12-23 实测边界：1m 跨度 8 天可以、9 天被拒；起点 29/59/729 天前可以，再早一天被拒。
#: 1m 跨度取 7 不取 8：夏令时结束那周的 8 个自然日实际多 1 小时，会越界。
_INTRADAY_LIMITS = {
    '1m': (7, 29),
    '5m': (None, 59),
    '15m': (None, 59),
    '30m': (None, 59),
    '1h': (None, 729),
}


def _today_et() -> datetime.date:
    """Yahoo 按美东时间算保留期。本机在东八区，用本地日期会差一天。"""
    return datetime.datetime.now(ZoneInfo('America/New_York')).date()


def plan_windows(interval: str, start: Optional[str], end: Optional[str],
                 today: datetime.date) -> List[Tuple[Optional[str], Optional[str]]]:
    """把 [start, end) 切成 Yahoo 肯接受的若干段，从旧到新。日线等无限制的粒度原样返回。

    start 早于保留期的收到保留期起点；整段都已过期则返回空列表。
    """
    span, keep = _INTRADAY_LIMITS.get(interval, (None, None))
    if keep is None or (start is None and span is None):
        return [(start, end)]

    floor = today - datetime.timedelta(days=keep)
    lo = max(datetime.date.fromisoformat(start[:10]), floor) if start else floor
    hi = datetime.date.fromisoformat(end[:10]) if end else today + datetime.timedelta(days=1)
    step = datetime.timedelta(days=span) if span else hi - lo
    windows = []
    while lo < hi:
        nxt = min(lo + step, hi)
        windows.append((lo.isoformat(), nxt.isoformat()))
        lo = nxt
    return windows


class YFinanceSource(BaseSource):
    def download(self, ticker: str, interval: str = '1d',
                 start: Optional[str] = None, end: Optional[str] = None) -> Optional[pd.DataFrame]:
        windows = plan_windows(interval, start, end, _today_et())
        if start and windows and windows[0][0][:10] > start[:10]:
            logger.warning('[%s] Yahoo 的 %s 数据只保留到 %s，%s 至此的缺口已无法补回',
                           ticker, interval, windows[0][0], start[:10])
        frames = []
        for win_start, win_end in windows:
            df = self._fetch(ticker, interval, win_start, win_end)
            if df is None:
                # 失败就停，只交出连续的前段。增量起点取的是库里最新时间戳：若跳过这段、
                # 写入更新的数据，中间的洞以后再也不会被补。
                break
            frames.append(df)
        return pd.concat(frames) if frames else None

    def _fetch(self, ticker: str, interval: str,
               start: Optional[str], end: Optional[str]) -> Optional[pd.DataFrame]:
        """单次请求（含重试）。失败或为空返回 None。"""
        last_error = None
        for attempt in range(1, 4):
            try:
                # **必须用 Ticker().history()，不能用 yf.download()**：后者内部有
                # 全局共享状态，多线程并发调用时结果会互相串——实测 4 线程下请求
                # SPY/GLD/USO/BNO 全部拿回 AAPL 的数据，请求 AAPL 拿回 AMZN+GOOG。
                # 配合下面把二级列名压成一级的处理，别人的数据会被静默写进本标的，
                # 全程不报错。库里 18 个美股标的因此全部被污染（313 条错值）。
                df = yf.Ticker(ticker).history(
                    start=start, end=end, interval=interval, auto_adjust=False)
                if df.empty:
                    raise ValueError(f'下载数据为空，请确认代码 {ticker} 有效')
                break
            except Exception as e:
                last_error = e
                logger.warning('[%s] 第 %d 次下载失败：%s', ticker, attempt, e)
                if attempt < 3:
                    time.sleep(2)
        else:
            logger.error('[%s] 下载失败，已重试 3 次。最后错误：%s', ticker, last_error)
            return None

        # 处理 yfinance 新版多级列名。**只在确认单一标的时才压平**——若返回了
        # 多个标的的列，压平会产生同名列并让 df[[...]] 静默取到别人的数据。
        if hasattr(df.columns, 'levels'):
            others = {c[1] for c in df.columns if isinstance(c, tuple) and len(c) > 1}
            if others - {ticker, ''}:
                logger.error('[%s] 返回了其他标的的列 %s，判定为数据串位，丢弃本次结果',
                             ticker, sorted(others))
                return None
            df.columns = [col[0] for col in df.columns]

        df = df.rename(columns={
            'Open': 'open', 'High': 'high', 'Low': 'low',
            'Close': 'close', 'Adj Close': 'adj_close', 'Volume': 'volume'
        })

        # index 转为字符串时间戳
        if interval == '1d':
            df.index = df.index.strftime('%Y-%m-%d')
        else:
            df.index = df.index.strftime('%Y-%m-%d %H:%M:%S')
        df.index.name = 'datetime'

        return df[['open', 'high', 'low', 'close', 'adj_close', 'volume']]
