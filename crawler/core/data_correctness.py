"""数据正确性抽样对账：库里的行情 vs 数据源实时返回。

**为什么需要它**：data_health 查的是新鲜度与缺口——"有没有数据"、"是不是最新"。
但 2026-06-26 起 yf.download 的并发串位把 18 个美股标的的数据全写错了，
持续两个多月无人察觉：格式合法、OHLC 自洽、成交量合理、无缺口、不过期，
**任何只看库内自身的检查都发现不了**。唯一能挡住的机制是拿外部源对账。

两条设计要点：

1. **比对是纯函数**（`compare_series`），取数在外面。这样能不打网络测出边界：
   时区错位、空交集、复权口径差异——尤其时区，我在排查那次 bug 时正是拿
   纽约当地时间去对 UTC，得出过一组完全错误的结论。
2. **时间戳按库里的口径对齐**。库存的是数据源原生索引 strftime 的结果，
   美股分钟线即纽约当地时间；比对时必须 `tz_localize(None)` 而非转 UTC。
"""
import argparse
import re
from typing import Dict, List, Optional

import numpy as np
import pandas as pd

from crawler.common.cn_stocks import is_cn_etf
from crawler.common.logger import get_logger
from crawler.db.database import get_conn

logger = get_logger(__name__)

_CN_TICKER_PATTERN = re.compile(r'^\d{6}\.(SH|SZ)$')

#: 相对偏差超过此值即判为不符。取 1% 而非更严：数据源自身的复权/精度差异
#: 通常在 0.1% 量级，而真正的串位差着数十个百分点，1% 能干净分开两者。
_TOLERANCE = 0.01
#: 抽样窗口。只查近期——串位是采集期发生的，历史行早已写定不会再变。
_SAMPLE_DAYS = 20
#: 单个序列最多比对的 bar 数，防止分钟线把一次检查拖成几分钟。
_MAX_BARS = 200


def compare_series(db: pd.Series, ref: pd.Series,
                   tolerance: float = _TOLERANCE) -> Dict:
    """比对两条以时间戳字符串为索引的收盘价序列。纯函数，不打网络。

    返回 {overlap, mismatches, worst, worst_db, worst_ref, ratio}。
    **交集为空时 overlap=0**，调用方须当作"无法判定"而非"通过"——我在排查
    并发串位时就因为时区错位得到过空交集/错位交集，若当成通过会漏掉真问题。
    """
    if db is None or ref is None or db.empty or ref.empty:
        return dict(overlap=0, mismatches=0, worst=None, worst_db=None,
                    worst_ref=None, ratio=0.0)
    j = pd.DataFrame({'db': db, 'ref': ref}).dropna()
    if j.empty:
        return dict(overlap=0, mismatches=0, worst=None, worst_db=None,
                    worst_ref=None, ratio=0.0)
    # 用 np.nan 而非 pd.NA：后者会把列变成 object dtype，后续 idxmax 直接报
    # "reduction operation 'argmax' not allowed"，等于一条 0 价把整次核对搞崩。
    ref_nonzero = j['ref'].replace(0, np.nan)
    rel = (j['db'] - j['ref']).abs() / ref_nonzero
    rel = rel.dropna()
    bad = rel[rel > tolerance]
    worst = rel.idxmax() if len(rel) else None
    return dict(
        overlap=int(len(j)),
        mismatches=int(len(bad)),
        worst=worst,
        worst_db=float(j.loc[worst, 'db']) if worst is not None else None,
        worst_ref=float(j.loc[worst, 'ref']) if worst is not None else None,
        ratio=float(len(bad) / len(j)) if len(j) else 0.0,
    )


def _db_series(ticker: str, interval: str, since: str) -> pd.Series:
    with get_conn() as conn:
        rows = conn.execute(
            'SELECT datetime, close FROM stock_prices '
            'WHERE ticker=? AND interval=? AND datetime>=? ORDER BY datetime DESC LIMIT ?',
            (ticker, interval, since, _MAX_BARS)).fetchall()
    if not rows:
        return pd.Series(dtype='float64')
    # 跳过 close 为 NULL 的行：分钟线某根无成交时 close 可能为空，float(None) 会崩；
    # 空值本就无法与参考值对账，排除即可（不影响串位检测）。
    return pd.Series({r[0]: float(r[1]) for r in rows if r[1] is not None}).sort_index()


def _ref_series(ticker: str, interval: str, since: str) -> Optional[pd.Series]:
    """取数据源的权威值。取不到返回 None（＝无法判定），绝不返回空序列冒充"通过"。"""
    if _CN_TICKER_PATTERN.match(ticker):
        return _ref_series_cn(ticker, interval, since)
    return _ref_series_us(ticker, interval, since)


def _ref_series_us(ticker: str, interval: str, since: str) -> Optional[pd.Series]:
    try:
        import yfinance as yf
        yf_iv = {'1d': '1d', '1h': '1h', '30m': '30m', '15m': '15m',
                 '5m': '5m', '1m': '1m'}.get(interval)
        if yf_iv is None:
            return None
        df = yf.Ticker(ticker).history(start=since, interval=yf_iv, auto_adjust=False)
    except Exception as e:
        logger.warning('%s %s: 取参考数据失败（%s）', ticker, interval, e)
        return None
    if df is None or df.empty:
        return None
    idx = df.index
    # **必须去时区而不是转 UTC**：库里存的是数据源原生索引 strftime 的结果，
    # 美股分钟线即纽约当地时间。转 UTC 会整体偏 4~5 小时，比对到错误的 bar。
    if getattr(idx, 'tz', None) is not None:
        idx = idx.tz_localize(None)
    fmt = '%Y-%m-%d' if interval == '1d' else '%Y-%m-%d %H:%M:%S'
    return pd.Series(df['Close'].values, index=idx.strftime(fmt)).astype('float64')


def _ref_series_cn(ticker: str, interval: str, since: str) -> Optional[pd.Series]:
    """A 股走 akshare。仅支持日线——分钟线是滚动窗口，起止不可控，对账没有意义。

    EastMoney 主、sina 降级——与采集器同款兜底。EastMoney（stock_zh_a_hist）从本机
    常年 Connection aborted，只用它会让 A 股对账永远"未能核对"；采集器早已靠 sina
    降级正常写库，参考侧不跟上就形成"数据其实是对的、检查却天天报错"的假象。
    """
    if interval != '1d':
        return None
    import akshare as ak
    symbol = ticker.split('.')[0]
    end = pd.Timestamp.today().strftime('%Y%m%d')
    etf = is_cn_etf(ticker)             # 股票接口取不到 ETF，走基金接口

    # 主：EastMoney
    try:
        fetch = ak.fund_etf_hist_em if etf else ak.stock_zh_a_hist
        df = fetch(symbol=symbol, period='daily',
                   start_date=since.replace('-', ''), end_date=end, adjust='')
        if df is not None and not df.empty:
            return pd.Series(df['收盘'].astype(float).values,
                             index=pd.to_datetime(df['日期']).dt.strftime('%Y-%m-%d'))
    except Exception as e:
        logger.warning('%s: EastMoney 参考取数失败，降级 sina（%s）', ticker, e)

    # 降级：sina（stock_zh_a_daily，需 sh/sz/bj 前缀）
    suffix = ticker.split('.')[1].lower() if '.' in ticker else 'sh'
    prefix = suffix if suffix in ('sh', 'sz', 'bj') else 'sh'
    try:
        if etf:
            df = ak.fund_etf_hist_sina(symbol=prefix + symbol)
            df = df[pd.to_datetime(df['date']) >= since]
        else:
            df = ak.stock_zh_a_daily(symbol=prefix + symbol, start_date=since,
                                     end_date=pd.Timestamp.today().strftime('%Y-%m-%d'),
                                     adjust='')
        if df is not None and not df.empty:
            return pd.Series(df['close'].astype(float).values,
                             index=pd.to_datetime(df['date']).dt.strftime('%Y-%m-%d'))
    except Exception as e:
        logger.warning('%s: sina 参考取数也失败（%s）', ticker, e)
    return None


def check_correctness(intervals: Optional[List[str]] = None,
                      sample_days: int = _SAMPLE_DAYS) -> List[dict]:
    """对每个 (ticker, interval) 抽样对账。默认只查日线——分钟线量大且
    yfinance 有 60 天保留限制，全量对账会显著拖慢日常健康检查。"""
    intervals = intervals or ['1d']
    since = (pd.Timestamp.today() - pd.Timedelta(days=sample_days)).strftime('%Y-%m-%d')
    with get_conn() as conn:
        series = conn.execute(
            'SELECT DISTINCT ticker, interval FROM stock_prices '
            'WHERE interval IN (%s) ORDER BY ticker, interval'
            % ','.join('?' * len(intervals)), intervals).fetchall()

    out = []
    for ticker, interval in series:
        db = _db_series(ticker, interval, since)
        ref = _ref_series(ticker, interval, since)
        if ref is None:
            out.append(dict(ticker=ticker, interval=interval, status='unknown',
                            overlap=0, mismatches=0, detail='参考数据不可用'))
            continue
        r = compare_series(db, ref)
        if r['overlap'] == 0:
            # 空交集不等于通过：时区错位、窗口不重叠都会走到这里
            status, detail = 'unknown', '与参考数据无重叠时间戳'
        elif r['mismatches'] == 0:
            status, detail = 'ok', ''
        else:
            status = 'corrupt'
            detail = (f"最差 {r['worst']}：库 {r['worst_db']:.2f} vs 源 "
                      f"{r['worst_ref']:.2f}")
        out.append(dict(ticker=ticker, interval=interval, status=status,
                        overlap=r['overlap'], mismatches=r['mismatches'],
                        detail=detail))
    return out


def format_correctness_alert(results: List[dict]) -> Optional[str]:
    """构造告警文本。无问题返回 None。

    unknown 也要报：它意味着"没查成"，而不是"没问题"。把查不成当通过，
    正是这类缺陷能长期潜伏的原因。
    """
    corrupt = [r for r in results if r['status'] == 'corrupt']
    unknown = [r for r in results if r['status'] == 'unknown']
    if not corrupt and not unknown:
        return None
    lines = ['🔴 <b>数据正确性告警</b>']
    if corrupt:
        lines.append('\n<b>与数据源不符（疑似写错标的 / 采集缺陷）：</b>')
        for r in corrupt:
            lines.append(f"• {r['ticker']} {r['interval']}："
                         f"{r['mismatches']}/{r['overlap']} 根不符　{r['detail']}")
    if unknown:
        names = '、'.join(f"{r['ticker']}({r['interval']})" for r in unknown[:8])
        more = f" 等 {len(unknown)} 项" if len(unknown) > 8 else ''
        lines.append(f'\n<b>未能核对</b>（不等于没问题）：{names}{more}')
    return '\n'.join(lines)


def main():
    p = argparse.ArgumentParser(description='数据正确性抽样对账')
    p.add_argument('--notify', action='store_true', help='发现问题时经 Telegram 告警')
    p.add_argument('--intervals', default='1d', help='逗号分隔，如 1d,1h')
    p.add_argument('--days', type=int, default=_SAMPLE_DAYS, help='抽样回看天数')
    args = p.parse_args()

    results = check_correctness(args.intervals.split(','), args.days)
    ok = sum(1 for r in results if r['status'] == 'ok')
    print(f'共核对 {len(results)} 个序列，一致 {ok} 个')
    for r in results:
        flag = {'ok': '✓', 'corrupt': '✗', 'unknown': '?'}[r['status']]
        print(f"  {flag} {r['ticker']:12} {r['interval']:4} "
              f"{r['mismatches']}/{r['overlap']} 不符  {r['detail']}")

    if args.notify:
        text = format_correctness_alert(results)
        if text:
            from utils.notifier import send_message
            sent = send_message(text, parse_mode='HTML')
            print(f"[Telegram] 告警推送 {'成功' if sent else '失败/未配置'}")
        else:
            print('[Telegram] 全部一致，无需告警')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
