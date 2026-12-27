"""数据健康检查：每 (ticker, interval) 的最新 bar、过期天数与缺口。

判定：
- 对 DB 中实际存在的每个 (ticker, interval) 序列检查
- 日线：对交易日历逐交易日核对缺口（A 股用 akshare 日历严格核；美股用工作日近似，
  标 gap_approx=True 不参与告警，避免节假日误报）
- 分钟线：新浪为滚动窗口、历史不可逐根核，仅校验最新交易日是否有数据
- 新鲜度容差 1 个交易日（当日数据收盘后才出，避免盘中误报"过期"）

可独立运行：`python -m crawler.core.data_health [--notify]`，发现过期 / 缺口经 Telegram 告警。
"""
import argparse
import datetime
import re
from functools import lru_cache
from typing import List, Optional
from zoneinfo import ZoneInfo

import pandas as pd

from crawler.common.logger import get_logger
from crawler.db.database import get_conn, get_latest_date

logger = get_logger(__name__)

_CN_TICKER_PATTERN = re.compile(r'^\d{6}\.(SH|SZ)$')
_STALE_TOLERANCE_DAYS = 1   # 容差：落后 ≤1 个交易日仍算新鲜
_GAP_WINDOW_DAYS = 30       # 缺口只看最近 N 天（近期洞才可行动，避免老停牌/节假日噪音）
_GAP_LIST_CAP = 20          # 缺口明细最多列出条数


def _is_cn(ticker: str) -> bool:
    return bool(_CN_TICKER_PATTERN.match(ticker))


@lru_cache(maxsize=1)
def _cn_trading_days() -> Optional[pd.DatetimeIndex]:
    """A 股全量交易日历（缓存）。不可用时返回 None。"""
    try:
        import akshare as ak
        cal = ak.tool_trade_date_hist_sina()
        return pd.to_datetime(cal['trade_date'])
    except Exception as e:
        logger.warning('A 股交易日历不可用：%s', e)
        return None


def _trading_days_between(ticker: str, start: str, end: str) -> tuple:
    """返回 [start, end] 间应有的交易日（date 字符串集合）与是否为近似。

    A 股：用 akshare 日历（严格）。美股：用工作日（近似，含节假日误差）。
    """
    s, e = pd.Timestamp(start), pd.Timestamp(end)
    if _is_cn(ticker):
        cal = _cn_trading_days()
        if cal is not None:
            days = cal[(cal >= s) & (cal <= e)]
            return {d.strftime('%Y-%m-%d') for d in days}, False
    # 美股或日历缺失：工作日近似
    days = pd.bdate_range(s, e)
    return {d.strftime('%Y-%m-%d') for d in days}, True


def _market_effective_today(ticker: str) -> str:
    """按市场所在时区返回「最近一个已收盘自然日」，作为新鲜度核对基准。

    美股用 America/New_York、A 股用 Asia/Shanghai：未到当日收盘则以昨日为准。
    避免用北京「今天」核美股日线而误报——美股与北京时差使其日线天然滞后 1~2 天。
    """
    if _is_cn(ticker):
        now = datetime.datetime.now(ZoneInfo('Asia/Shanghai'))
        close_hour = 15
    else:
        now = datetime.datetime.now(ZoneInfo('America/New_York'))
        close_hour = 16
    d = now.date()
    if now.hour < close_hour:
        d -= datetime.timedelta(days=1)
    return d.strftime('%Y-%m-%d')


def _expected_last_trading_day(ticker: str, today: Optional[str] = None) -> str:
    """市场时区下 <= 最近已收盘自然日 的最近应有交易日。

    today 显式传入则覆盖（便于测试）；否则按市场时区算，避免跨时区误报。
    """
    base = today or _market_effective_today(ticker)
    days, _ = _trading_days_between(ticker, (pd.Timestamp(base) - pd.Timedelta(days=10)).strftime('%Y-%m-%d'), base)
    return max(days) if days else base


def _distinct_series() -> List[tuple]:
    with get_conn() as c:
        return c.execute(
            'SELECT DISTINCT ticker, interval FROM stock_prices ORDER BY ticker, interval'
        ).fetchall()


def _present_dates(ticker: str, interval: str) -> List[str]:
    """该序列已有的所有 bar 日期（date 部分，去重升序）。"""
    with get_conn() as c:
        rows = c.execute(
            'SELECT DISTINCT substr(datetime,1,10) FROM stock_prices '
            'WHERE ticker = ? AND interval = ? ORDER BY 1',
            (ticker, interval),
        ).fetchall()
    return [r[0] for r in rows]


def _stale_days(ticker: str, latest_date: str, expected_last: str) -> int:
    """latest 之后到 expected_last 之间还差几个交易日。"""
    if latest_date >= expected_last:
        return 0
    days, _ = _trading_days_between(ticker, latest_date, expected_last)
    # 不含 latest 自身
    return max(0, len([d for d in days if d > latest_date]))


def check_health(today: Optional[str] = None) -> List[dict]:
    """对 DB 中每个 (ticker, interval) 返回健康状态。

    每项：{ticker, interval, last_bar, stale_days, status, gaps, gap_count, gap_approx}
    status ∈ {fresh, stale, missing}；另含 gap_count>0 表示有缺口。
    """
    results = []
    for ticker, interval in _distinct_series():
        latest = get_latest_date(ticker, interval=interval)
        expected_last = _expected_last_trading_day(ticker, today)  # today=None → 按市场时区

        if not latest:
            results.append(dict(ticker=ticker, interval=interval, last_bar=None,
                                stale_days=None, status='missing',
                                gaps=[], gap_count=0, gap_approx=False))
            continue

        last_date = latest[:10]
        stale = _stale_days(ticker, last_date, expected_last)
        status = 'fresh' if stale <= _STALE_TOLERANCE_DAYS else 'stale'

        # 缺口检测：仅日线，且只看最近窗口（近期的洞才可能是采集失败、可行动；
        # 老停牌 / 节假日无意义）。分钟线为滚动窗口不逐根核。
        gaps, gap_approx = [], False
        if interval == '1d':
            present = set(_present_dates(ticker, interval))
            if present:
                recent_from = max(min(present),
                                  (pd.Timestamp(last_date) - pd.Timedelta(days=_GAP_WINDOW_DAYS)).strftime('%Y-%m-%d'))
                expected, gap_approx = _trading_days_between(ticker, recent_from, last_date)
                gaps = sorted(d for d in (expected - present) if d >= recent_from)
        results.append(dict(
            ticker=ticker, interval=interval, last_bar=latest,
            stale_days=stale, status=status,
            gaps=gaps[:_GAP_LIST_CAP], gap_count=len(gaps), gap_approx=gap_approx,
        ))
    return results


def format_health_alert(results: List[dict]) -> Optional[str]:
    """构造告警文本：过期序列 + 缺口（仅严格日历的缺口参与告警，近似不报）。无问题返回 None。"""
    stale = [r for r in results if r['status'] in ('stale', 'missing')]
    gappy = [r for r in results if r['gap_count'] > 0 and not r['gap_approx']]
    if not stale and not gappy:
        return None

    lines = ['⚠️ <b>数据健康告警</b>']
    if stale:
        lines.append('\n<b>过期 / 缺失：</b>')
        for r in stale:
            if r['status'] == 'missing':
                lines.append(f"• {r['ticker']} {r['interval']}：无数据")
            else:
                lines.append(f"• {r['ticker']} {r['interval']}：落后 {r['stale_days']} 个交易日（最新 {r['last_bar'][:10]}）")
    if gappy:
        lines.append('\n<b>缺口：</b>')
        for r in gappy:
            sample = '、'.join(r['gaps'][:5])
            more = f" 等 {r['gap_count']} 处" if r['gap_count'] > 5 else ''
            lines.append(f"• {r['ticker']} {r['interval']}：缺 {sample}{more}")
    return '\n'.join(lines)


def main():
    parser = argparse.ArgumentParser(description='数据健康检查')
    parser.add_argument('--notify', action='store_true', help='发现问题时经 Telegram 告警')
    args = parser.parse_args()

    results = check_health()
    fresh = sum(1 for r in results if r['status'] == 'fresh' and r['gap_count'] == 0)
    print(f'共 {len(results)} 个序列，新鲜无缺口 {fresh} 个')
    for r in results:
        flag = '✓' if (r['status'] == 'fresh' and r['gap_count'] == 0) else '✗'
        gap = f" 缺口{r['gap_count']}{'(近似)' if r['gap_approx'] else ''}" if r['gap_count'] else ''
        print(f"  {flag} {r['ticker']:12} {r['interval']:4} {r['status']:8} 最新={r['last_bar'] or '-'}{gap}")

    if args.notify:
        text = format_health_alert(results)
        if text:
            from utils.notifier import send_message
            ok = send_message(text, parse_mode='HTML')
            print(f"[Telegram] 告警推送 {'成功' if ok else '失败/未配置'}")
        else:
            print('[Telegram] 全部健康，无需告警')


if __name__ == '__main__':
    main()
