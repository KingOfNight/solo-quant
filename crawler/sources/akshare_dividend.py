"""A 股分红派息数据（akshare）。

与 `akshare_source.py` 的分工：那个抓 OHLCV 时序，这里抓**分红事件**——
两者数据形状不同（事件表 vs 时序表），故不复用 BaseSource 契约。

为什么需要它：2018-01 至今，股息占总收益 招行 62%、工行 72%。只看 OHLCV 会
系统性低估大半收益，也无法计算股息率这个高股息股最有效的估值锚。

⚠️ 为什么不直接用 `adjust='hfq'` 省事：实测 EastMoney 的后复权序列与不复权序列
**互不自洽**。招行 2024-08-05~2025-07-10 期间无任何分红，不复权涨 +50.3%，
后复权只有 +36.8%，复权因子在无公司行为的情况下从 5.3464 漂到 4.8659（4005 个
交易日里有 1926 天在下跌，而它本应单调不减）。用它算出的年化会系统性偏低。
故总收益须由本模块的分红事件自建，并用「无分红区间应与不复权完全相等」验算。

缓存：分红一年只发生 1-2 次，按天落盘缓存即可，避免每次信号都打网络。
"""
import datetime
import os
import re
from typing import List, NamedTuple, Optional

from crawler.common.cn_stocks import is_cn_etf
from crawler.common.logger import get_logger

logger = get_logger(__name__)

_TICKER_PATTERN = re.compile(r'^(\d{6})\.(SH|SZ)$')

#: 缓存目录：与 crawler/data 同级，避免污染项目根
_CACHE_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                          'data', '_dividend_cache')


class Dividend(NamedTuple):
    """一次已实施的现金分红。

    ex_date 为除权除息日——**从这天起股价扣除分红**，也是计入 TTM 的时点。
    announce_date 为公告日，做 point-in-time 回测时应以它判断"何时可知"。
    """
    ex_date: datetime.date
    dps: float                      # 每股派息（元），已由「每 10 股」折算
    announce_date: Optional[datetime.date]


def _cache_path(symbol: str) -> str:
    today = datetime.date.today().isoformat()
    return os.path.join(_CACHE_DIR, f'{symbol}_{today}.csv')


def _parse_etf(df) -> List[Dividend]:
    """接口给的是截至各除息日的**累计**每份分红，相邻两次相减才是当次金额。"""
    import pandas as pd
    out, prev = [], 0.0
    for day, total in sorted(zip(pd.to_datetime(df['日期']), df['累计分红'].astype(float))):
        if total > prev:
            out.append(Dividend(ex_date=day.date(), dps=round(total - prev, 6), announce_date=None))
        prev = total
    return out


def fetch_dividends(ticker: str, use_cache: bool = True) -> List[Dividend]:
    """取该标的全部**已实施**的现金分红，按除权日升序。

    只保留「进度 == 实施」的记录：预案/股东大会通过的分红尚未落地，
    计入会让股息率虚高，把还没发生的钱当成已到手的收益。

    场内 ETF 同样支持（另一个接口，见 _parse_etf）；黄金 ETF 这类从不分红的返回空列表。
    """
    m = _TICKER_PATTERN.match(ticker)
    if not m:
        raise ValueError(f'A 股 ticker 必须形如 "<6位代码>.SH" 或 ".SZ"，收到：{ticker!r}')
    symbol = m.group(1)

    import pandas as pd

    path = _cache_path(symbol)
    df = None
    if use_cache and os.path.exists(path):
        try:
            df = pd.read_csv(path)
        except Exception as e:                      # 缓存损坏不该拖垮取数
            logger.warning('[%s] 分红缓存读取失败，改走网络：%s', ticker, e)

    if df is None:
        import akshare as ak
        try:
            if is_cn_etf(ticker):
                df = ak.fund_etf_dividend_sina(symbol=ticker[-2:].lower() + symbol)
            else:
                df = ak.stock_history_dividend_detail(symbol=symbol, indicator='分红')
        except Exception as e:
            logger.error('[%s] 分红数据抓取失败：%s', ticker, e)
            return []
        try:
            os.makedirs(_CACHE_DIR, exist_ok=True)
            df.to_csv(path, index=False)
        except OSError as e:                        # 缓存写不进去不影响本次结果
            logger.warning('[%s] 分红缓存写入失败：%s', ticker, e)

    if is_cn_etf(ticker):
        return _parse_etf(df)

    if df is None or df.empty or '进度' not in df.columns:
        logger.warning('[%s] 分红数据为空或结构异常', ticker)
        return []

    out: List[Dividend] = []
    for _, row in df[df['进度'] == '实施'].iterrows():
        ex = pd.to_datetime(row.get('除权除息日'), errors='coerce')
        if pd.isna(ex):
            continue                                # 已实施但无除权日 → 无法定位，跳过
        try:
            dps = float(row.get('派息', 0)) / 10.0   # 「派息」口径为每 10 股
        except (TypeError, ValueError):
            continue
        if dps <= 0:
            continue                                # 纯送股/转增，无现金分红
        ann = pd.to_datetime(row.get('公告日期'), errors='coerce')
        out.append(Dividend(ex_date=ex.date(), dps=dps,
                            announce_date=None if pd.isna(ann) else ann.date()))
    out.sort(key=lambda d: d.ex_date)
    return out
