"""固定配比 · 调仓提醒（A 股）。规则与依据见 em-backtrader/strategies/allocation.py。

每个交易日收盘后检查一次，偏离超过 5 个百分点才给出调仓清单，平时没有动作。

持仓记录存在 app_settings（每套实例各自一份），按「你会照做」来推进：第一次给出建仓方案，
之后每次推送调仓清单并送达后，自动更新成调整后的持仓。实际不同时用 --set 改正：

    python scripts/allocation_signal.py                                 # 看当前状态，不推送
    python scripts/allocation_signal.py --set 601398.SH=1000,600036.SH=100 --cash 10000
    python scripts/allocation_signal.py --capital 300000                # 按这笔本金重新建仓
    python scripts/allocation_signal.py --backtest 2014-01-02           # 用同一套规则回测
"""
import argparse
import json
import os
import sys
from typing import Dict, Optional

import pandas as pd

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT_ROOT)
sys.path.insert(0, os.path.join(PROJECT_ROOT, 'em-backtrader'))

from crawler.common.cn_stocks import is_cn_etf
from crawler.db.database import query_prices
from crawler.db.settings import get_value, set_value
from crawler.sources.akshare_dividend import fetch_dividends
from strategies.allocation import (  # type: ignore
    BAND, NAMES, TARGETS, apply, rebalance, simulate, total_value, weights,
)

_HOLDINGS_KEY = 'allocation.holdings'
#: 没有持仓记录时按这个本金给建仓方案。不取更小：一手国债 ETF 约 1.4 万元，本金太小凑不准比例
DEFAULT_CAPITAL = 200_000.0
#: 从不分红的标的。其余的取到空列表只可能是接口失败
_NEVER_PAYS = {'518880.SH'}


def load_holdings() -> Optional[dict]:
    """最近一次调仓（或手工设置）之后的持仓：{shares, cash, as_of}。"""
    raw = get_value(_HOLDINGS_KEY)
    return json.loads(raw) if raw else None


def save_holdings(shares: Dict[str, int], cash: float, as_of: str) -> None:
    set_value(_HOLDINGS_KEY, json.dumps({'shares': shares, 'cash': round(cash, 2), 'as_of': as_of}))


def compute() -> dict:
    """当前配比、是否需要调仓、调仓清单。只读，不改持仓记录。"""
    prices, dates = {}, {}
    since = (pd.Timestamp.today() - pd.Timedelta(days=40)).strftime('%Y-%m-%d')
    for t in TARGETS:
        df = query_prices(t, start=since, interval='1d')
        if df is None or df.empty:
            return {'ok': False, 'reason': f'{t} {NAMES[t]} 近 40 天没有日线数据'}
        prices[t], dates[t] = float(df['close'].iloc[-1]), str(df.index[-1])[:10]
    # 四个标的必须是同一天的价格，否则算出来的比例没有意义：取最慢的那天，由调用方判断是否过期
    date = min(dates.values())

    held = load_holdings()
    shares = {t: int(held['shares'].get(t, 0)) if held else 0 for t in TARGETS}
    # 记录停在上次调仓那天，此后到账的股息在这里补上
    received = 0.0
    for t in TARGETS:
        if not shares[t] or t in _NEVER_PAYS:
            continue
        divs = fetch_dividends(t)
        if not divs:                    # 当成 0 的话，一旦当天调仓，这笔股息就从记录里永久消失
            return {'ok': False, 'reason': f'{NAMES[t]} 的分红数据取不到'}
        received += shares[t] * sum(d.dps for d in divs if held['as_of'] < d.ex_date.isoformat() <= date)
    cash = held['cash'] + received if held else DEFAULT_CAPITAL

    trades = rebalance(shares, cash, prices)
    after_shares, after_cash = apply(shares, cash, prices, trades)
    return {
        'ok': True, 'date': date, 'dates': dates, 'prices': prices, 'first': not any(shares.values()),
        'since': held['as_of'] if held else None, 'dividends': received,
        'shares': shares, 'cash': cash, 'total': total_value(shares, cash, prices),
        'weights': weights(shares, cash, prices), 'trades': trades,
        'after': {'shares': after_shares, 'cash': after_cash,
                  'weights': weights(after_shares, after_cash, prices)},
    }


def record(r: dict) -> None:
    """把调仓后的持仓记下来。只应在清单确认送达后调用。"""
    save_holdings(r['after']['shares'], r['after']['cash'], r['date'])


def _mix(w: Dict[str, float]) -> str:
    return '　'.join(f'{NAMES[t]} {w[t] * 100:.0f}%' for t in TARGETS)


def format_telegram(r: dict) -> str:
    if not r['trades']:
        return (f"<b>⚖️ 固定配比 · 不用调仓</b>\n信号日：{r['date']}\n{_mix(r['weights'])}\n\n"
                f'<i>任一标的偏离目标超过 {BAND * 100:.0f} 个百分点才需要动。</i>')
    if r['first']:
        head = [f"<b>⚖️ 固定配比 · 建仓方案</b>\n信号日：{r['date']}　按本金 ¥{r['total']:,.0f} 估算"]
    else:
        head = [f"<b>⚖️ 固定配比 · 该调仓了</b>\n信号日：{r['date']}"]
        for t in TARGETS:
            gap = (r['weights'][t] - TARGETS[t]) * 100
            if abs(gap) <= BAND * 100:
                continue
            head.append(f"{NAMES[t]} 占 {r['weights'][t] * 100:.1f}%，"
                        f"{'高于' if gap > 0 else '低于'}目标 {TARGETS[t] * 100:.0f}% {abs(gap):.1f} 个百分点")
    # 先卖后买：买入要用卖出的钱
    orders = [f"{'🔴 卖出' if d < 0 else '🟢 买入'} <b>{NAMES[t]}</b> <code>{t[:6]}</code> "
              f"{abs(d):,} {'份' if is_cn_etf(t) else '股'} ≈ ¥{abs(d) * r['prices'][t]:,.0f}"
              for t, d in sorted(r['trades'].items(), key=lambda x: x[1] * r['prices'][x[0]])]
    fix = '--capital 换本金' if r['first'] else '--set 改正'
    return '\n'.join(head + [''] + orders + [
        '', f"调整后：{_mix(r['after']['weights'])}",
        '', '<i>次日开盘附近成交即可，不用抢时间。系统按你会照做来记录持仓，'
            f'实际不同时用 scripts/allocation_signal.py {fix}。</i>'])


def backtest(start: str) -> None:
    px = {t: query_prices(t, start=start, interval='1d') for t in TARGETS}
    days = px['601398.SH'].index
    late = [t for t, d in px.items() if d.empty or d.index[0] > days[0]]
    if late:
        sys.exit(f'{"、".join(late)} 在 {days[0].date()} 之前没有数据，请把起点往后移')
    col = lambda name: {t: px[t][name].reindex(days).ffill().tolist() for t in TARGETS}  # noqa: E731
    divs = {}
    for t in TARGETS:
        s = pd.Series({pd.Timestamp(d.ex_date): d.dps for d in fetch_dividends(t)}, dtype=float)
        divs[t] = s.reindex(days).fillna(0.0).tolist()
    navs, triggers = simulate(list(days), col('open'), col('close'), divs)
    nav = pd.Series(navs, index=days)
    years = (days[-1] - days[0]).days / 365.25
    ends = pd.concat([nav.iloc[[0]], nav.groupby(nav.index.year).last()])
    print(f'{days[0].date()} ~ {days[-1].date()}　年化 {((nav.iloc[-1] / nav.iloc[0]) ** (1 / years) - 1) * 100:.1f}%'
          f'　最大回撤 {(nav / nav.cummax() - 1).min() * 100:.1f}%'
          f'　最差年 {ends.pct_change().min() * 100:.1f}%　触发调仓 {len(triggers)} 次')
    print('触发日：' + '、'.join(str(d.date()) for d in triggers))


def main():
    p = argparse.ArgumentParser(description='固定配比 · 调仓提醒')
    p.add_argument('--set', dest='holdings', help='改正持股数，如 601398.SH=1000,600036.SH=100；没写到的按 0')
    p.add_argument('--cash', type=float, default=0.0, help='与 --set 一起用：可用现金')
    p.add_argument('--capital', type=float, help='清空记录，按这笔本金重新给建仓方案')
    p.add_argument('--backtest', metavar='YYYY-MM-DD', help='从该日起回测')
    args = p.parse_args()

    if args.backtest:
        return backtest(args.backtest)
    if args.holdings is not None or args.capital:
        shares = {t: 0 for t in TARGETS}
        for part in filter(None, (args.holdings or '').split(',')):
            t, _, n = part.partition('=')
            if t.strip() not in TARGETS or not n.strip().isdigit():
                p.error(f'无法识别 {part!r}，标的只能是 {"、".join(TARGETS)}，股数为非负整数')
            shares[t.strip()] = int(n)
        cash = args.capital if args.capital else args.cash
        if cash <= 0 and not any(shares.values()):
            p.error('持股与现金不能都是 0')
        save_holdings(shares, cash, str(pd.Timestamp.today().date()))
        print('持仓记录已更新')

    r = compute()
    if not r['ok']:
        sys.exit(r['reason'])
    print(f"信号日 {r['date']}　总资产 ¥{r['total']:,.0f}　现金 ¥{r['cash']:,.0f}"
          + (f"（含 {r['since']} 以来股息 ¥{r['dividends']:,.0f}）" if r['dividends'] else ''))
    for t in TARGETS:
        print(f"  {t} {NAMES[t]}　{r['shares'][t]:>8,} × {r['prices'][t]:.3f}"
              f"　占 {r['weights'][t] * 100:5.1f}%（目标 {TARGETS[t] * 100:.0f}%）")
    print('建仓：' if r['first'] else '需要调仓：' if r['trades'] else '不用调仓')
    for t, d in r['trades'].items():
        print(f"  {'买入' if d > 0 else '卖出'} {NAMES[t]} {abs(d):,} ≈ ¥{abs(d) * r['prices'][t]:,.0f}")


if __name__ == '__main__':
    main()
