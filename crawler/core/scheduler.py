"""
每日数据调度器
- 每天 15:30（A 股收盘后约 30 分钟）独立拉取 A 股数据并推送均值回归信号（不依赖美股链路）
- 每天 18:00（本地时间，美东市场收盘后约 1 小时）自动下载所有标的数据并写入数据库
- 18:05 附加拉取波动率指数与情绪指标（VIX/VVIX/SKEW + CNN Fear & Greed）
- 默认数据源：auto（yfinance 主、IB 备，yfinance 失败/为空再走 IB）
- 运行方式：
    python crawler/core/scheduler.py                              # 持续调度（日线 + 分钟线 + 指数）
    python crawler/core/scheduler.py --once                       # 立即执行一次（日线, auto 源）
    python crawler/core/scheduler.py --once --interval 5m         # 5 分钟线（auto）
    python crawler/core/scheduler.py --once --source ib           # 强制 IB，失败不降级
    python crawler/core/scheduler.py --once --source yfinance     # 强制 yfinance
    python crawler/core/scheduler.py --once --interval 1d \
        --source ib --start 2006-01-01                            # 全量回补日线
    python crawler/core/scheduler.py --once --task indices        # 只跑波动率指数 + 情绪指标
    python crawler/core/scheduler.py --once --task signals        # A 股自拉数据 + 均值回归信号 + Telegram（独立于美股）
    python crawler/core/scheduler.py --once --task both           # 日线 + 指数都跑
    python crawler/core/scheduler.py --once --source ib --account paper   # IB Paper(7497)
    python crawler/core/scheduler.py --once --source ib --account live    # IB 正式(7496)
"""
import argparse
import concurrent.futures
import datetime
import os
import re
import socket
import sys
import time
from typing import Optional, Tuple
from zoneinfo import ZoneInfo

import pandas as pd
import schedule

# 路径设置：从项目根目录导入
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from crawler.common.stocks import Stocks
from crawler.common.cn_stocks import CN_DAILY, CN_STOCKS
from crawler.common.indices import VOLATILITY_INDICES, SENTIMENT_INDICATORS
from crawler.common.logger import get_logger
from crawler.db.database import (
    init_db, insert_ohlcv, get_latest_date,
    init_indices_tables, insert_market_indices, get_latest_market_index,
    insert_market_sentiment, get_latest_sentiment,
)
from crawler.core.signal_tasks import (
    signals_update, grid_signals_update, allocation_signals_update,
    activated_strategies_update, data_correctness_update,
    data_correctness_intraday_update, _last_trading_day)
from crawler.db.settings import get_value, set_value
from crawler.sources import get_source
from crawler.sources.yfinance_source import YFinanceSource
from crawler.sources.cnn_fear_greed_source import CNNFearGreedSource
from ib_connect.config import add_ib_args, load_ib_config

logger = get_logger(__name__)

# 额外的 ETF 列表（不在 Stocks 枚举中）
ETF_TICKERS = ['USO', 'BNO', 'GLD', 'SPY', 'QTUM']

# 源选择 → 尝试顺序
_SOURCE_CANDIDATES = {
    'auto': ['yfinance', 'ib'],
    'ib': ['ib'],
    'yfinance': ['yfinance'],
    'akshare': ['akshare'],
}

# A 股 ticker 形态：6 位数字 + .SH/.SZ，强制走 akshare 源
_CN_TICKER_PATTERN = re.compile(r'^\d{6}\.(SH|SZ)$')

# 标的间限速（所有源生效，对 yfinance 无害）
_TICKER_PACING_SLEEP = 0.5

# 单标的单次下载硬超时（秒）。yfinance 无内建超时，曾出现卡 16 分钟拖垮整轮。
_DOWNLOAD_TIMEOUT = 90

# 下载并发度（可配置）。并行下载、串行写库；触发数据源限频时下调。
_DOWNLOAD_WORKERS = int(os.environ.get('QUANT_DOWNLOAD_WORKERS', '4'))


def _run_with_timeout(fn, timeout_sec, *args, **kwargs):
    """在独立线程执行 fn，超时抛 concurrent.futures.TimeoutError。

    超时后底层调用仍在后台线程运行（无法强杀），但主流程立即解除阻塞、
    继续处理其余标的——把"单点卡死"隔离成"单点缺失"。shutdown(wait=False)
    确保不等待挂起任务。
    """
    ex = concurrent.futures.ThreadPoolExecutor(max_workers=1)
    fut = ex.submit(fn, *args, **kwargs)
    try:
        return fut.result(timeout=timeout_sec)
    finally:
        ex.shutdown(wait=False)


def _download_with_fallback(ticker: str, interval: str,
                            start: Optional[str], end: Optional[str],
                            source_name: str = 'auto') -> Tuple[Optional[pd.DataFrame], Optional[str]]:
    """按 source_name 指定的顺序尝试数据源，返回 (DataFrame, 成功的源名)。

    - source_name='auto' → 先 yfinance 后 ib（yfinance 不依赖 Gateway 在线，
      作为 EOD 主源更稳；顺序定义见 _SOURCE_CANDIDATES）
    - source_name='ib' / 'yfinance' / 'akshare' → 仅尝试指定源，失败不降级
    """
    candidates = _SOURCE_CANDIDATES.get(source_name)
    if candidates is None:
        raise ValueError(f'未知 source：{source_name}，可选：{list(_SOURCE_CANDIDATES)}')

    last_fail_src = None
    for name in candidates:
        try:
            src = get_source(name)
            df = _run_with_timeout(
                src.download, _DOWNLOAD_TIMEOUT,
                ticker, interval=interval, start=start, end=end,
            )
        except concurrent.futures.TimeoutError:
            logger.warning('%s: %s 源下载超时（>%ds），跳过该源', ticker, name, _DOWNLOAD_TIMEOUT)
            last_fail_src = name
            continue
        except Exception as e:
            logger.warning('%s: %s 源异常（%s），尝试下一个', ticker, name, e)
            last_fail_src = name
            continue
        if df is not None and not df.empty:
            if last_fail_src:
                logger.warning('%s: 从 %s 降级到 %s 成功', ticker, last_fail_src, name)
            return df, name
        logger.warning('%s: %s 源返回空，尝试下一个', ticker, name)
        last_fail_src = name
    return None, None


def _resolve_window(ticker: str, interval: str, start_override: Optional[str],
                    end_override: Optional[str], today: str) -> Optional[Tuple[str, Optional[str]]]:
    """计算该标的的下载窗口 (start, end)；返回 None 表示应跳过（含 A 股非日线、已最新）。

    内含一次 get_latest_date 的 DB 读（WAL 下多线程各持独立连接，并发读安全）。
    """
    is_cn = bool(_CN_TICKER_PATTERN.match(ticker))
    if is_cn and interval != '1d':
        logger.info('%s: A 股仅支持日线，跳过 interval=%s', ticker, interval)
        return None

    if start_override is not None:
        start = start_override
    else:
        latest = get_latest_date(ticker, interval=interval)
        if latest:
            start = _next_day_str(latest) if interval == '1d' else latest[:10]
            if interval == '1d' and start > today:
                logger.info('%s: 已是最新（%s），跳过', ticker, latest)
                return None
        else:
            start = '2006-01-01' if interval == '1d' else None
            logger.info('%s: 无历史数据，开始全量下载（from %s）', ticker, start or '近期')

    end = end_override if end_override is not None else today
    return start, end


def _download_one(ticker: str, interval: str, source: str,
                  start_override: Optional[str], end_override: Optional[str],
                  today: str) -> Tuple[str, Optional[pd.DataFrame], Optional[str]]:
    """worker：计算窗口 + 下载（不写库）。返回 (ticker, df, used_src)。

    在线程池中并行执行；每个 worker 自带限速 sleep，配合并发度控制请求速率。
    下载本身仍受 `_download_with_fallback` 内的 90s 超时保护。
    """
    try:
        window = _resolve_window(ticker, interval, start_override, end_override, today)
        if window is None:
            return ticker, None, None
        start, end = window
        is_cn = bool(_CN_TICKER_PATTERN.match(ticker))
        src_name = 'akshare' if is_cn else source
        df, used_src = _download_with_fallback(ticker, interval, start, end, source_name=src_name)
        if df is None or df.empty:
            logger.info('%s: 无新数据（所有候选源均失败或返回空）', ticker)
        if _TICKER_PACING_SLEEP > 0:
            time.sleep(_TICKER_PACING_SLEEP)
        return ticker, df, used_src
    except Exception:
        logger.exception('%s: 下载失败', ticker)
        return ticker, None, None


def daily_update(interval: str = '1d', source: str = 'auto',
                 start_override: Optional[str] = None,
                 end_override: Optional[str] = None):
    """下载所有标的数据并写入数据库。

    - interval: '1d' / '1h' / '30m' / '15m' / '5m' / '1m'
    - source: 'auto'（默认，IB 主 yfinance 备）/ 'ib' / 'yfinance'
    - start_override / end_override: 若非 None 则覆盖增量逻辑，对所有标的使用固定范围

    下载并行（线程池，QUANT_DOWNLOAD_WORKERS 可配，默认 4），写库回主线程串行
    （配合 WAL 避免写竞争）。单只标的卡死被 90s 超时隔离，不拖垮整轮。
    """
    logger.info('开始数据更新（interval=%s, source=%s, 并发=%d）...', interval, source, _DOWNLOAD_WORKERS)
    init_db()
    today = datetime.date.today().strftime('%Y-%m-%d')
    total_written = 0
    tickers = [s.value for s in Stocks] + ETF_TICKERS + list(CN_DAILY)

    with concurrent.futures.ThreadPoolExecutor(max_workers=_DOWNLOAD_WORKERS) as ex:
        futures = [
            ex.submit(_download_one, t, interval, source, start_override, end_override, today)
            for t in tickers
        ]
        for fut in concurrent.futures.as_completed(futures):
            ticker, df, used_src = fut.result()
            if df is None or df.empty:
                continue
            try:
                n = insert_ohlcv(ticker, df, interval=interval)  # 主线程串行写
                total_written += n
                logger.info('%s: 写入 %d 条（interval=%s, source=%s）', ticker, n, interval, used_src)
            except Exception:
                logger.exception('%s: 写库失败', ticker)

    logger.info('更新完成，共写入 %d 条记录。', total_written)


def _next_day_str(latest: str) -> str:
    """latest 可能是 'YYYY-MM-DD' 或更完整的时间戳；按日线推进一天"""
    return (datetime.date.fromisoformat(latest[:10]) + datetime.timedelta(days=1)).strftime('%Y-%m-%d')


def indices_update():
    """下载波动率指数（yfinance）与情绪指标（CNN F&G），写入独立表。

    - VIX/VVIX/SKEW：yfinance 单源（IB 的 STK/SMART/USD 路径不适用指数）
    - CNN Fear & Greed：CNNFearGreedSource 抓取 JSON 端点
    - 增量：按 symbol/indicator 的最新 datetime 向后拉取
    - 错误隔离：单个指标失败不影响其他
    """
    logger.info('开始指数/情绪指标更新...')
    init_db()
    init_indices_tables()
    today = datetime.date.today().strftime('%Y-%m-%d')
    total_written = 0

    # 1. VIX / VVIX / SKEW —— yfinance 日线
    yf_src = YFinanceSource()
    for symbol in VOLATILITY_INDICES:
        try:
            latest = get_latest_market_index(symbol)
            if latest:
                start = _next_day_str(latest)
                if start > today:
                    logger.info('%s: 已是最新（%s），跳过', symbol, latest)
                    continue
            else:
                start = '2006-01-01'
                logger.info('%s: 无历史数据，开始全量下载（from %s）', symbol, start)

            df = yf_src.download(symbol, interval='1d', start=start, end=today)
            if df is None or df.empty:
                logger.info('%s: 无新数据', symbol)
                continue
            n = insert_market_indices(symbol, df)
            total_written += n
            logger.info('%s: 写入 %d 条（market_indices）', symbol, n)
        except Exception:
            logger.exception('%s: 指数更新失败', symbol)
        finally:
            if _TICKER_PACING_SLEEP > 0:
                time.sleep(_TICKER_PACING_SLEEP)

    # 2. CNN Fear & Greed —— 独立端点
    if 'CNN_FEAR_GREED' in SENTIMENT_INDICATORS:
        try:
            cnn = CNNFearGreedSource()
            latest = get_latest_sentiment('CNN_FEAR_GREED')
            # CNN 端点默认返回近一年，start 参数可指定起点；为节省带宽，仅在首次采集时传早期日期
            # CNN 端点历史回溯不早于 2021；首次采集用 2021-01-01，后续走默认（最近一年）
            start = None if latest else '2021-01-01'
            df = cnn.download('CNN_FEAR_GREED', interval='1d', start=start)
            if df is None or df.empty:
                logger.info('CNN_FEAR_GREED: 无新数据')
            else:
                if latest:
                    df = df[df.index > latest]
                if df.empty:
                    logger.info('CNN_FEAR_GREED: 已是最新（%s），跳过', latest)
                else:
                    n = insert_market_sentiment('CNN_FEAR_GREED', df)
                    total_written += n
                    logger.info('CNN_FEAR_GREED: 写入 %d 条（market_sentiment）', n)
        except Exception:
            logger.exception('CNN_FEAR_GREED: 情绪更新失败')

    logger.info('指数/情绪更新完成，共写入 %d 条。', total_written)


def news_update(symbols: Optional[list] = None,
                start_override: Optional[str] = None,
                end_override: Optional[str] = None):
    """从 Alpaca News API 拉取并入库（含 VADER 情绪打分）。

    缺少 Alpaca 凭据时仅打 warning 跳过，不抛错。
    """
    from crawler.sources.alpaca_news_source import fetch_and_store, _get_credentials
    if _get_credentials() is None:
        logger.warning('未配置 ALPACA_API_KEY_ID / ALPACA_API_SECRET，跳过新闻更新')
        return

    if symbols is None:
        symbols = [s.value for s in Stocks] + ETF_TICKERS

    try:
        n = fetch_and_store(symbols, start=start_override, end=end_override)
        logger.info('新闻更新完成，新增 %d 条', n)
    except Exception:
        logger.exception('新闻更新失败')


def _fetch_cn_stocks():
    """独立拉取 A 股日线（akshare，内置 sina 降级），增量写入 DB。

    供 A 股信号在收盘后尽早自给数据，不依赖 18:00 的 daily_update（其受美股
    yfinance 阻塞会拖慢整条链路）。
    """
    init_db()
    today = datetime.date.today().strftime('%Y-%m-%d')
    src = get_source('akshare')
    for ticker in CN_DAILY:
        try:
            latest = get_latest_date(ticker, interval='1d')
            if latest:
                start = _next_day_str(latest)
                if start > today:
                    logger.info('%s: 已是最新（%s），跳过', ticker, latest)
                    continue
            else:
                start = '2006-01-01'
            df = src.download(ticker, '1d', start, today)
            if df is None or df.empty:
                logger.info('%s: 无新数据', ticker)
                continue
            n = insert_ohlcv(ticker, df, interval='1d')
            logger.info('%s: 写入 %d 条（A 股独立拉取）', ticker, n)
        except Exception:
            logger.exception('%s: A 股独立拉取失败', ticker)


# A 股信号：当天数据未就绪时的重试参数（单线程调度，重试 sleep 期间会阻塞本轮其它任务）
_CN_SIGNAL_RETRY_MINUTES = 5
_CN_SIGNAL_MAX_ATTEMPTS = 3  # 首次 + 2 次重试


def _cn_data_fresh(reference_day: str) -> bool:
    """所有 A 股标的的最新日线是否已到 reference_day（最近交易日）。"""
    for t in CN_DAILY:
        latest = get_latest_date(t, interval='1d')
        if not latest or latest[:10] < reference_day:
            return False
    return True


#: 每条 A 股信号最后一次**成功送达**的信号日（存 app_settings），用于去重
_CN_PUSHED_KEY = 'push.cn_signal_day.{}'


def _push_once(task: str, push_fn, signal_day: Optional[str], dedupe: bool = True) -> None:
    """推一条 A 股信号；同一信号日已成功推过则跳过。

    17:00 槽位每天都跑，而周末/节假日没有新 bar，三条信号会与上一交易日逐字
    相同——2026-08-05 起 60 轮推送里有 20 轮是这样的原样重发。

    signal_day 为 None 表示数据过期：不去重、照发（消息自带过期警告），也不记账，
    否则数据补齐后那一天会被误当成「已推送过」而跳过。
    只有 push_fn 返回 True（确认送达）才记账：失败/异常留给下一轮重试，于是
    周末那一轮从「原样重发」变成「补发上个交易日没送达的」。
    """
    key = _CN_PUSHED_KEY.format(task)
    if dedupe and signal_day is not None and get_value(key) == signal_day:
        logger.info('%s：信号日 %s 已推送过（非交易日或重复触发），本轮跳过', task, signal_day)
        return
    if push_fn() is True and signal_day is not None:
        try:
            set_value(key, signal_day)
        except Exception:
            logger.exception('%s：记录已推送信号日失败（下一轮可能重复推送）', task)


def cn_signals_update(dedupe: bool = True):
    """A 股专用槽位：收盘后拉数据 + 算信号 + 推送，与美股链路解耦。

    A 股 15:00 收盘，本任务排在 17:00（EOD 数据一般收盘 1h 内定稿）。若当天数据
    仍未就绪，隔 _CN_SIGNAL_RETRY_MINUTES 分钟重试，最多 _CN_SIGNAL_MAX_ATTEMPTS 次；
    仍不新鲜则照发（signals_update 带"数据过期警告"兜底）。

    dedupe=True（定时槽位）：同一信号日的三条信号只推一次（见 _push_once）。
    手动 `--once --task signals` 传 False——手动跑就是要推，与网页「立即推送」一致。
    """
    logger.info('开始 A 股信号流程（独立槽位 17:00）...')
    reference_day = _last_trading_day(datetime.date.today().strftime('%Y-%m-%d'))
    fresh = False
    for attempt in range(1, _CN_SIGNAL_MAX_ATTEMPTS + 1):
        _fetch_cn_stocks()
        if _cn_data_fresh(reference_day):
            fresh = True
            logger.info('A 股当天数据（%s）已就绪', reference_day)
            break
        if attempt < _CN_SIGNAL_MAX_ATTEMPTS:
            logger.warning('A 股当天数据（%s）未就绪，%d 分钟后重试（剩 %d 次）',
                           reference_day, _CN_SIGNAL_RETRY_MINUTES, _CN_SIGNAL_MAX_ATTEMPTS - attempt)
            time.sleep(_CN_SIGNAL_RETRY_MINUTES * 60)
        else:
            logger.warning('A 股当天数据（%s）经 %d 次尝试仍未就绪，照发（含过期警告）',
                           reference_day, _CN_SIGNAL_MAX_ATTEMPTS)
    signal_day = reference_day if fresh else None
    _push_once('mean_reversion', signals_update, signal_day, dedupe)
    _push_once('deep_grid', grid_signals_update, signal_day, dedupe)
    # 三个信号各自成条消息：择时（均值回归/网格）与仓位管理（固定配比）性质不同，
    # 混在一条里会让人误以为是同一套建议。固定配比平时不发，只在需要调仓时推；
    # 手动触发（dedupe=False）则总是推一条当前状态。
    _push_once('allocation', lambda: allocation_signals_update(force=not dedupe), signal_day, dedupe)
    # 已启用策略排在信号推送**之后**：先让人看到信号，再执行下单，
    # 万一下单环节出问题，信号本身已经推出去了，不至于两头都没有。
    activated_strategies_update()
    # 对账排在最后：它要拿当天刚落库的数据去比，早于下载就无意义。
    data_correctness_update()


# A 股分钟级粒度（sina 滚动窗口，收盘后一次性采集累积）
CN_INTRADAY_INTERVALS = ['1m', '5m', '15m', '30m', '1h']

# 分钟采集超时防护：akshare 的 sina 接口 internal requests 不设超时，连接 hang 住会让
# 本进程僵死不退——launchd 一次性任务的旧实例还活着就不启动新实例，导致每日 15:40
# 被静默跳过（2026-08-07 曾因此断更 11 天）。socket 层掐断 hang，墙钟层再兜一道。
_CN_INTRADAY_SOCKET_TIMEOUT = 30   # 单次 socket 读的上限（秒）
_CN_INTRADAY_FETCH_TIMEOUT = 120   # 单标的×粒度下载的墙钟上限（含 sina→EM 降级重试）


def cn_intraday_update():
    """A 股分钟线采集（收盘后一次性，非实时、不做日内策略）。

    纯为数据完整性：sina 分钟为固定滚动窗口（1m 仅约 8 天），错过即永久丢失，
    故每日收盘后拉一次，INSERT OR REPLACE 幂等入 stock_prices，DB 端长期累积
    超出 sina 窗口的历史。每个标的×粒度独立 try，失败隔离。
    """
    logger.info('开始 A 股分钟线采集（CN_INTRADAY_INTERVALS=%s）...', CN_INTRADAY_INTERVALS)
    init_db()
    # 从 socket 层给所有网络读设默认超时，掐断 sina 接口无超时导致的永久 hang
    socket.setdefaulttimeout(_CN_INTRADAY_SOCKET_TIMEOUT)
    src = get_source('akshare')
    total = 0
    for ticker in CN_STOCKS:
        for interval in CN_INTRADAY_INTERVALS:
            try:
                # 再加一层墙钟超时：把"单点卡死"隔离成"单点缺失"，不拖垮整轮采集与进程退出
                df = _run_with_timeout(src.download, _CN_INTRADAY_FETCH_TIMEOUT,
                                       ticker, interval=interval)
                if df is None or df.empty:
                    logger.info('%s [%s]: 无数据', ticker, interval)
                    continue
                n = insert_ohlcv(ticker, df, interval=interval)
                total += n
                logger.info('%s [%s]: 写入/更新 %d 条', ticker, interval, n)
            except Exception:
                logger.exception('%s [%s]: A 股分钟采集失败', ticker, interval)
            finally:
                if _TICKER_PACING_SLEEP > 0:
                    time.sleep(_TICKER_PACING_SLEEP)
    logger.info('A 股分钟线采集完成，共写入/更新 %d 条。', total)


ET = ZoneInfo('America/New_York')


def is_trading_hours() -> bool:
    """判断当前是否在美股交易时段（美东周一至周五 9:30-16:00）"""
    now = datetime.datetime.now(ET)
    if now.weekday() >= 5:
        return False
    t = now.time()
    return datetime.time(9, 30) <= t <= datetime.time(16, 0)


INTRADAY_INTERVALS = ['1m', '5m', '15m', '30m', '1h']


def minute_update(source: str = 'auto'):
    """分钟级数据采集，仅在交易时段内执行"""
    if not is_trading_hours():
        logger.info('非美股交易时段，跳过分钟级数据采集')
        return
    daily_update(interval='5m', source=source)


#: 各粒度的最小重拉间隔（分钟）＝该粒度自身的周期。调度器每 5 分钟触发一次，
#: 但对 1h 线来说一天只产生 7 根 bar，每 5 分钟去拉纯属浪费，也是限流风险来源。
#: 按自身周期拉，请求量从 78×5=390 次/日降到 202 次/日（20 个标的即 7800→4040）。
_INTRADAY_MIN_PERIOD_MIN = {'1m': 5, '5m': 5, '15m': 15, '30m': 30, '1h': 60}

#: 各粒度上次实际采集的时刻。进程内状态：重启后全部立即重拉一次，
#: 这正是想要的——重启往往意味着刚补过洞或改过配置。
_last_intraday_run: dict = {}


def _intraday_due(interval: str, now: Optional[datetime.datetime] = None) -> bool:
    """该粒度是否到了重拉时间。纯判断，便于单测覆盖边界。"""
    period = _INTRADAY_MIN_PERIOD_MIN.get(interval)
    if not period:
        return True
    last = _last_intraday_run.get(interval)
    if last is None:
        return True
    now = now or datetime.datetime.now()
    # 用 >= period-1 分钟而非严格 >= period：调度器 tick 有秒级抖动，
    # 严格比较会让 15m/30m/1h 每次都差几秒而顺延到下一轮，实际变成 2 倍周期。
    return (now - last).total_seconds() >= (period - 1) * 60


def intraday_update(source: str = 'auto'):
    """交易时段内增量采集分钟级粒度，各粒度按自身周期拉（见 _INTRADAY_MIN_PERIOD_MIN）。"""
    if not is_trading_hours():
        logger.info('非美股交易时段，跳过分钟级数据采集')
        return
    skipped = []
    for interval in INTRADAY_INTERVALS:
        if not _intraday_due(interval):
            skipped.append(interval)
            continue
        try:
            daily_update(interval=interval, source=source)
            _last_intraday_run[interval] = datetime.datetime.now()
        except Exception:
            # 不记时间戳：失败的这轮不该占用配额，下一 tick 应立即重试
            logger.exception('intraday_update 失败 interval=%s', interval)
    if skipped:
        logger.info('分钟级采集：本轮跳过 %s（未到各自周期）', '/'.join(skipped))


def run_scheduler(source: str = 'auto'):
    """启动定时调度：A 股信号 17:00 / 美股日线 18:00 / 指数 18:05 / 分钟级 每 5 分钟。

    A 股信号 17:00（收盘后约 2h，EOD 数据一般已定稿；未就绪则内部重试）。
    （A 股分钟线已移出进程内调度，改由 launchd com.quant.cn_intraday 每日 15:40
    独立触发——不受本调度器进程崩溃/休眠影响、避免与本进程重复拉 sina；
    休眠错过则下次唤醒补跑。launchd 本身不唤醒机器，要准点需配合 pmset/禁止休眠。）
    """
    logger.info('调度器启动：A 股信号 17:00 / 美股日线 18:00 / 指数 18:05 / 分钟级 %s 每 5 分钟（交易时段）；A 股分钟由 launchd 15:40 独立触发，source=%s（Ctrl+C 退出）',
                INTRADAY_INTERVALS, source)
    schedule.every().day.at('17:00').do(cn_signals_update)
    schedule.every().day.at('18:00').do(daily_update, interval='1d', source=source)
    schedule.every().day.at('18:05').do(indices_update)
    # 分钟级对账独立成周任务：序列数是日线 4 倍、每条上百根 bar，
    # 塞进日常槽位会明显拖长；yfinance 分钟数据保留 60 天，周频足够。
    schedule.every().saturday.at('10:00').do(data_correctness_intraday_update)
    schedule.every(5).minutes.do(intraday_update, source=source)
    while True:
        schedule.run_pending()
        time.sleep(60)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='每日数据下载调度器')
    parser.add_argument('--once', action='store_true', help='立即执行一次后退出')
    parser.add_argument('--task', default='daily',
                        choices=['daily', 'indices', 'news', 'signals', 'cn_intraday', 'both', 'all'],
                        help="任务类型：daily=股票/ETF 日线（默认）；indices=波动率+情绪指标；"
                             "news=Alpaca 新闻；signals=A 股拉取+均值回归信号+Telegram（自给数据）；"
                             "cn_intraday=A 股分钟线采集（1m/5m/15m/30m/1h）；"
                             "both=daily+indices；all=五者都跑")
    parser.add_argument('--interval', default='1d',
                        help='数据粒度（仅 --task daily 有效；默认 1d，支持 1h / 30m / 15m / 5m / 1m）')
    parser.add_argument('--source', default='auto', choices=['ib', 'yfinance', 'auto'],
                        help='数据源（默认 auto，yfinance 主 IB 备；仅对 --task daily 生效）')
    parser.add_argument('--start', default=None,
                        help='起始日期 YYYY-MM-DD（覆盖增量逻辑，对所有标的生效）')
    parser.add_argument('--end', default=None,
                        help='结束日期 YYYY-MM-DD（默认今天）')
    add_ib_args(parser)
    args = parser.parse_args()

    # 把 --account / --ib-* 解析结果写回环境变量，后续 IBSource() 构造时读取
    ib_cfg = load_ib_config(account=args.account, host=args.ib_host,
                            port=args.ib_port, client_id=args.ib_client_id)
    os.environ['IB_ACCOUNT'] = ib_cfg.account
    os.environ['IB_GATEWAY_HOST'] = ib_cfg.host
    os.environ['IB_GATEWAY_PORT'] = str(ib_cfg.port)
    os.environ['IB_CLIENT_ID'] = str(ib_cfg.client_id)
    logger.info('IB 连接配置：%s', ib_cfg.describe())

    if args.once:
        if args.task in ('daily', 'both', 'all'):
            daily_update(interval=args.interval, source=args.source,
                         start_override=args.start, end_override=args.end)
        if args.task in ('indices', 'both', 'all'):
            indices_update()
        if args.task in ('news', 'all'):
            news_update(start_override=args.start, end_override=args.end)
        if args.task in ('signals', 'all'):
            cn_signals_update(dedupe=False)      # 手动触发：不去重
        if args.task in ('cn_intraday', 'all'):
            cn_intraday_update()
    else:
        run_scheduler(source=args.source)
