import datetime
import re
import time
from typing import Optional

import pandas as pd

from crawler.sources.base import BaseSource
from crawler.common.cn_stocks import is_cn_etf
from crawler.common.logger import get_logger

logger = get_logger(__name__)

_TICKER_PATTERN = re.compile(r'^(\d{6})\.(SH|SZ)$')

_STD_COLS = ['open', 'high', 'low', 'close', 'adj_close', 'volume']

# interval → akshare 分钟 period 参数
_MIN_PERIOD = {'1m': '1', '5m': '5', '15m': '15', '30m': '30', '1h': '60'}


class AkshareSource(BaseSource):
    """A 股数据源适配器（akshare）。

    - ticker 必须为 `<6位代码>.<SH|SZ>` 形态，内部剥后缀传给 akshare
    - 日线（interval='1d'）：股票 EastMoney 主、sina 备；场内 ETF 相反（见 _download_etf_daily）
    - 分钟线（1m/5m/15m/30m/1h）：sina 主、EastMoney 备（EM 分钟端点长期不稳）；
      sina 返回固定滚动窗口（约 1970 根，1m≈8 天 / 5m≈2 月 / 60m≈2 年），不支持
      自定义起止，由调用方每日收盘后采集 + DB 端 INSERT OR REPLACE 幂等累积历史
    - 首期不复权（adjust=''），DataFrame 的 adj_close 填与 close 相同的值
    """

    def download(self, ticker: str, interval: str = '1d',
                 start: Optional[str] = None, end: Optional[str] = None) -> Optional[pd.DataFrame]:
        m = _TICKER_PATTERN.match(ticker)
        if not m:
            raise ValueError(
                f'A 股 ticker 必须形如 "<6位代码>.SH" 或 "<6位代码>.SZ"，收到：{ticker!r}'
            )
        symbol = m.group(1)
        exchange = m.group(2)  # SH / SZ

        if interval == '1d':
            return self._download_daily(ticker, symbol, exchange, start, end)
        if interval in _MIN_PERIOD:
            return self._download_minute(ticker, symbol, exchange, _MIN_PERIOD[interval])
        logger.error('[%s] akshare 不支持的 interval=%s（支持 1d / %s）',
                     ticker, interval, '/'.join(_MIN_PERIOD))
        return None

    # ── 日线 ──────────────────────────────────────────────

    def _download_daily(self, ticker, symbol, exchange, start, end) -> Optional[pd.DataFrame]:
        today = datetime.date.today().strftime('%Y-%m-%d')
        start_str = start or '2006-01-01'
        end_str = end or today

        if is_cn_etf(ticker):
            return self._download_etf_daily(ticker, symbol, exchange, start_str, end_str)

        df = self._try_eastmoney(ticker, symbol, start_str, end_str)
        if df is not None and not df.empty:
            return df

        logger.warning('[%s] EastMoney 失败，降级 sina 端点', ticker)
        df = self._try_sina(ticker, symbol, exchange, start_str, end_str)
        if df is not None and not df.empty:
            logger.info('[%s] sina 降级成功', ticker)
            return df

        logger.error('[%s] akshare 日线全部端点失败（EastMoney + sina）', ticker)
        return None

    def _try_eastmoney(self, ticker: str, symbol: str,
                       start_str: str, end_str: str) -> Optional[pd.DataFrame]:
        import akshare as ak

        start_date = start_str.replace('-', '')
        end_date = end_str.replace('-', '')
        last_error = None
        for attempt in range(1, 4):
            try:
                df = ak.stock_zh_a_hist(
                    symbol=symbol, period='daily',
                    start_date=start_date, end_date=end_date, adjust='',
                )
                if df is None or df.empty:
                    raise ValueError(f'EastMoney 返回空数据（symbol={symbol}）')
                df = df.rename(columns={
                    '日期': 'datetime', '开盘': 'open', '最高': 'high',
                    '最低': 'low', '收盘': 'close', '成交量': 'volume',
                })
                df['datetime'] = pd.to_datetime(df['datetime']).dt.strftime('%Y-%m-%d')
                df = df.set_index('datetime')
                df['adj_close'] = df['close']
                return df[_STD_COLS]
            except Exception as e:
                last_error = e
                logger.warning('[%s] EastMoney 第 %d 次下载失败：%s', ticker, attempt, e)
                if attempt < 3:
                    time.sleep(2)
        logger.warning('[%s] EastMoney 重试 3 次仍失败：%s', ticker, last_error)
        return None

    def _try_sina(self, ticker: str, symbol: str, exchange: str,
                  start_str: str, end_str: str) -> Optional[pd.DataFrame]:
        import akshare as ak

        sina_symbol = f"{exchange.lower()}{symbol}"  # sh601398 / sz000001
        last_error = None
        for attempt in range(1, 4):
            try:
                df = ak.stock_zh_a_daily(
                    symbol=sina_symbol,
                    start_date=start_str.replace('-', ''),
                    end_date=end_str.replace('-', ''),
                    adjust='',
                )
                if df is None or df.empty:
                    raise ValueError(f'sina 返回空数据（symbol={sina_symbol}）')
                df['datetime'] = pd.to_datetime(df['date']).dt.strftime('%Y-%m-%d')
                df = df.set_index('datetime')
                df['adj_close'] = df['close']
                return df[_STD_COLS]
            except Exception as e:
                last_error = e
                logger.warning('[%s] sina 第 %d 次下载失败：%s', ticker, attempt, e)
                if attempt < 3:
                    time.sleep(2)
        logger.warning('[%s] sina 重试 3 次仍失败：%s', ticker, last_error)
        return None

    def _download_etf_daily(self, ticker: str, symbol: str, exchange: str,
                            start_str: str, end_str: str) -> Optional[pd.DataFrame]:
        """场内 ETF 日线。股票用的两个端点都取不到 ETF，须走基金接口。

        sina 主、EastMoney 备：EastMoney 从本机常年断连，排在前面只会每次白等三轮重试。
        """
        import akshare as ak

        def sina():
            return ak.fund_etf_hist_sina(symbol=f'{exchange.lower()}{symbol}').rename(
                columns={'date': 'datetime'})

        def eastmoney():
            df = ak.fund_etf_hist_em(symbol=symbol, period='daily', adjust='').rename(columns={
                '日期': 'datetime', '开盘': 'open', '最高': 'high',
                '最低': 'low', '收盘': 'close', '成交量': 'volume',
            })
            df['volume'] = df['volume'] * 100            # EastMoney 单位是手，sina 是份
            return df

        for name, fetch in (('sina', sina), ('EastMoney', eastmoney)):
            for attempt in range(1, 4):
                try:
                    df = fetch()
                    if df is None or df.empty:
                        raise ValueError('返回空数据')
                    df['datetime'] = pd.to_datetime(df['datetime']).dt.strftime('%Y-%m-%d')
                    df = df.set_index('datetime').sort_index()
                    df['adj_close'] = df['close']
                    # 接口总是给全量，按窗口裁剪。裁完为空＝区间内没有新 bar，不是失败，不必重试
                    return df.loc[start_str:end_str, _STD_COLS]
                except Exception as e:
                    logger.warning('[%s] ETF 日线 %s 第 %d 次失败：%s', ticker, name, attempt, e)
                    if attempt < 3:
                        time.sleep(2)
        logger.error('[%s] ETF 日线全部端点失败（sina + EastMoney）', ticker)
        return None

    # ── 分钟线 ────────────────────────────────────────────

    def _download_minute(self, ticker, symbol, exchange, period) -> Optional[pd.DataFrame]:
        sina_symbol = f"{exchange.lower()}{symbol}"

        df = self._try_sina_min(ticker, sina_symbol, period)
        if df is not None and not df.empty:
            return df

        logger.warning('[%s] sina 分钟失败，降级 EastMoney 分钟', ticker)
        df = self._try_eastmoney_min(ticker, symbol, period)
        if df is not None and not df.empty:
            logger.info('[%s] EastMoney 分钟降级成功', ticker)
            return df

        logger.error('[%s] akshare 分钟全部端点失败（sina + EastMoney）', ticker)
        return None

    def _try_sina_min(self, ticker: str, sina_symbol: str, period: str) -> Optional[pd.DataFrame]:
        import akshare as ak

        last_error = None
        for attempt in range(1, 4):
            try:
                df = ak.stock_zh_a_minute(symbol=sina_symbol, period=period, adjust='')
                if df is None or df.empty:
                    raise ValueError(f'sina 分钟返回空（symbol={sina_symbol}, period={period}）')
                df = df.rename(columns={'day': 'datetime'})
                df['datetime'] = pd.to_datetime(df['datetime']).dt.strftime('%Y-%m-%d %H:%M:%S')
                df = df.set_index('datetime')
                for c in ['open', 'high', 'low', 'close', 'volume']:
                    df[c] = pd.to_numeric(df[c], errors='coerce')
                df['adj_close'] = df['close']
                return df[_STD_COLS]
            except Exception as e:
                last_error = e
                logger.warning('[%s] sina 分钟第 %d 次失败：%s', ticker, attempt, e)
                if attempt < 3:
                    time.sleep(2)
        logger.warning('[%s] sina 分钟重试 3 次仍失败：%s', ticker, last_error)
        return None

    def _try_eastmoney_min(self, ticker: str, symbol: str, period: str) -> Optional[pd.DataFrame]:
        import akshare as ak

        last_error = None
        for attempt in range(1, 4):
            try:
                df = ak.stock_zh_a_hist_min_em(symbol=symbol, period=period, adjust='')
                if df is None or df.empty:
                    raise ValueError(f'EastMoney 分钟返回空（symbol={symbol}, period={period}）')
                df = df.rename(columns={
                    '时间': 'datetime', '开盘': 'open', '最高': 'high',
                    '最低': 'low', '收盘': 'close', '成交量': 'volume',
                })
                df['datetime'] = pd.to_datetime(df['datetime']).dt.strftime('%Y-%m-%d %H:%M:%S')
                df = df.set_index('datetime')
                df['adj_close'] = df['close']
                return df[_STD_COLS]
            except Exception as e:
                last_error = e
                logger.warning('[%s] EastMoney 分钟第 %d 次失败：%s', ticker, attempt, e)
                if attempt < 3:
                    time.sleep(2)
        logger.warning('[%s] EastMoney 分钟重试 3 次仍失败：%s', ticker, last_error)
        return None
