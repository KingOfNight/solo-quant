"""检测并修复被写错标的的行情数据（yf.download 并发串位遗留）。

背景：2026-06-26 起 yf.download 的并发串位把 18 个美股标的的数据全写错，持续两个
多月无人察觉——格式合法、OHLC 自洽、无缺口、不过期，只有拿外部源对账才看得出来。
采集侧已修（改用 yf.Ticker().history()），但**已经写进库的错行不会自愈**，需要
删掉重拉。本脚本把当时的手工流程固化下来，避免在生产机上手搓 SQL。

用法：
    python scripts/repair_data.py                  # 只检测并报告，不改动任何数据
    python scripts/repair_data.py --apply          # 备份 → 删除 → 重拉 → 复验
    python scripts/repair_data.py --intervals 1d,1h --apply

**默认是 dry-run**：这个脚本会删数据，而误删无法从"错的数据"里恢复。
--apply 之前会先把整个库复制一份到 backups/，路径打印在日志里。
"""
import argparse
import datetime
import os
import shutil
import sys
from typing import Dict, List, Optional

import pandas as pd

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT_ROOT)

from crawler.common.logger import get_logger              # noqa: E402
from crawler.core.data_correctness import (                # noqa: E402
    _db_series, _ref_series, compare_series,
)
from crawler.db.database import DB_PATH, get_conn          # noqa: E402

logger = get_logger(__name__)

#: 回看多久去找最早的错误行。串位始于 2026-06-26，取 180 天留足余量；
#: 更早的历史是并发引入之前写的，没有这个缺陷。
_LOOKBACK_DAYS = 180
#: A 股分钟线走 sina 滚动窗口，起止不可控、无稳定历史锚点，既无法对账也无法回补。
_CN_SUFFIX = ('.SH', '.SZ', '.BJ')


def _is_cn(ticker: str) -> bool:
    return ticker.upper().endswith(_CN_SUFFIX)


# yfinance 分粒度的历史保留上限（天）：分钟线约 60 天、1h 约 730 天、日线不限。回看窗
# 超过上限时 yfinance 会拒绝整个请求、返回空，被误判成"无法核对"（30m 串位残留曾因此
# 漏修，得手动 --days 55 才够得着）。取 min 自动收窄即可，日线不在表里、保持不限。
_YF_MAX_LOOKBACK = {'1m': 7, '2m': 58, '5m': 58, '15m': 58, '30m': 58, '90m': 58, '1h': 720}


def _effective_lookback(interval: str, requested: int) -> int:
    return min(requested, _YF_MAX_LOOKBACK.get(interval, requested))


def find_corrupt(intervals: List[str], lookback_days: int = _LOOKBACK_DAYS) -> List[Dict]:
    """逐 (ticker, interval) 与数据源比对，定位**最早**的错误时间戳。

    返回最早点而非全部错点：删除要从最早那条开始整段清掉，中间留着正确行也无妨
    （重拉会覆盖），但漏掉最早的几条就等于没修干净。
    """
    with get_conn() as conn:
        series = conn.execute(
            'SELECT DISTINCT ticker, interval FROM stock_prices WHERE interval IN (%s) '
            'ORDER BY ticker, interval' % ','.join('?' * len(intervals)), intervals).fetchall()

    out = []
    for ticker, interval in series:
        if _is_cn(ticker) and interval != '1d':
            out.append(dict(ticker=ticker, interval=interval, status='skip',
                            earliest_bad=None, mismatches=0, overlap=0,
                            note='A 股分钟线为滚动窗口，无法对账也无法回补'))
            continue
        # 按粒度收窄回看窗，避免分钟线因超出 yfinance 60 天保留被整体拒绝
        since = (pd.Timestamp.today()
                 - pd.Timedelta(days=_effective_lookback(interval, lookback_days))
                 ).strftime('%Y-%m-%d')
        db = _db_series(ticker, interval, since)
        ref = _ref_series(ticker, interval, since)
        if ref is None or ref.empty:
            out.append(dict(ticker=ticker, interval=interval, status='unknown',
                            earliest_bad=None, mismatches=0, overlap=0,
                            note='参考数据取不到——不等于没问题，请稍后重试'))
            continue
        r = compare_series(db, ref)
        if r['overlap'] == 0:
            out.append(dict(ticker=ticker, interval=interval, status='unknown',
                            earliest_bad=None, mismatches=0, overlap=0,
                            note='与参考数据无重叠时间戳（检查时区口径）'))
            continue
        if r['mismatches'] == 0:
            out.append(dict(ticker=ticker, interval=interval, status='ok',
                            earliest_bad=None, mismatches=0, overlap=r['overlap'], note=''))
            continue
        j = pd.DataFrame({'db': db, 'ref': ref}).dropna()
        rel = (j['db'] - j['ref']).abs() / j['ref'].replace(0, float('nan'))
        earliest = rel[rel > 0.01].dropna().index.min()
        out.append(dict(ticker=ticker, interval=interval, status='corrupt',
                        earliest_bad=str(earliest), mismatches=r['mismatches'],
                        overlap=r['overlap'],
                        note=f"最差 {r['worst']}：库 {r['worst_db']:.2f} vs 源 {r['worst_ref']:.2f}"))
    return out


def backup_db() -> str:
    """整库复制。**删除前必做**——误删无法从错的数据里恢复。"""
    d = os.path.join(PROJECT_ROOT, 'backups')
    os.makedirs(d, exist_ok=True)
    dst = os.path.join(d, f'quant.db.{datetime.datetime.now():%Y%m%d_%H%M%S}.bak')
    shutil.copy2(DB_PATH, dst)
    size = os.path.getsize(dst) / 1024 / 1024
    logger.info('已备份数据库 → %s（%.0f MB）', dst, size)
    return dst


def delete_from(ticker: str, interval: str, since: str) -> int:
    with get_conn() as conn:
        n = conn.execute(
            'DELETE FROM stock_prices WHERE ticker=? AND interval=? AND datetime>=?',
            (ticker, interval, since)).rowcount
        conn.commit()
    return n


def refetch(interval: str, since: str) -> int:
    """用修好的采集器重拉。走 daily_update 而非直接调适配器——保持与日常采集
    完全同一条路径，否则"修复用的代码"和"日常用的代码"会各自演化。"""
    from crawler.core.scheduler import daily_update
    logger.info('重新拉取 interval=%s，起点 %s ...', interval, since)
    daily_update(interval=interval, source='yfinance', start_override=since)
    return 0


def main() -> int:
    p = argparse.ArgumentParser(description='检测并修复被写错标的的行情数据')
    p.add_argument('--apply', action='store_true',
                   help='真正执行修复（备份→删除→重拉→复验）。不加则只报告')
    p.add_argument('--intervals', default='1d,1h,30m,15m,5m', help='逗号分隔')
    p.add_argument('--days', type=int, default=_LOOKBACK_DAYS, help='回看天数')
    args = p.parse_args()
    intervals = [x.strip() for x in args.intervals.split(',') if x.strip()]

    logger.info('数据库：%s', DB_PATH)
    logger.info('检测中（粒度 %s，回看 %d 天）...', '/'.join(intervals), args.days)
    found = find_corrupt(intervals, args.days)

    corrupt = [r for r in found if r['status'] == 'corrupt']
    unknown = [r for r in found if r['status'] == 'unknown']
    ok = [r for r in found if r['status'] == 'ok']
    skip = [r for r in found if r['status'] == 'skip']

    print(f'\n共 {len(found)} 个序列：一致 {len(ok)}、受污染 {len(corrupt)}、'
          f'未能核对 {len(unknown)}、跳过 {len(skip)}')
    for r in corrupt:
        print(f"  ✗ {r['ticker']:<12}{r['interval']:<5}{r['mismatches']:>4}/{r['overlap']:<4} 不符"
              f"　最早 {r['earliest_bad']}　{r['note']}")
    for r in unknown:
        print(f"  ? {r['ticker']:<12}{r['interval']:<5}{r['note']}")

    if not corrupt:
        print('\n没有发现被污染的数据，无需修复。')
        # unknown 不算通过：查不成和没问题是两回事，用退出码区分便于自动化判断
        return 2 if unknown else 0

    if not args.apply:
        print('\n以上为**检测结果**，未改动任何数据。确认无误后加 --apply 执行修复。')
        return 1

    # ── 执行修复 ──────────────────────────────────
    backup_db()
    # 按 interval 汇总最早错误点：同一 interval 下统一从最早那天重拉一次，
    # 逐 ticker 分别拉会把请求量放大到没必要的程度
    plan: Dict[str, str] = {}
    for r in corrupt:
        d = r['earliest_bad'][:10]
        plan[r['interval']] = min(plan.get(r['interval'], d), d)

    total = 0
    for interval, since in sorted(plan.items()):
        affected = [r['ticker'] for r in corrupt if r['interval'] == interval]
        for t in affected:
            n = delete_from(t, interval, since)
            total += n
            logger.info('%s %s：删除 %d 行（%s 起）', t, interval, n, since)
    logger.info('共删除 %d 行', total)

    for interval, since in sorted(plan.items()):
        refetch(interval, since)

    print('\n复验中...')
    again = find_corrupt(intervals, args.days)
    still = [r for r in again if r['status'] == 'corrupt']
    if still:
        print(f'⚠️ 仍有 {len(still)} 个序列不符——修复未完成，请检查采集器：')
        for r in still:
            print(f"  ✗ {r['ticker']} {r['interval']}：{r['mismatches']}/{r['overlap']}")
        return 1
    print(f'✅ 修复完成，{len(again)} 个序列复验通过。备份保留在 backups/。')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
