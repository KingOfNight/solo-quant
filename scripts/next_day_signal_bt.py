"""基于 backtrader 真实指标的下一日信号生成器。

与 next_day_signal.py 的区别：
- 直接复用 MeanReversionStrategy 内部的 bt.indicators.BollingerBands /
  RSI_Safe / MovingAverageSimple — 数值与回测 100% 一致
- 让策略按回测规则照常交易，信号取它在最后一根 bar 上**真正做出的决定**，
  并附带模型持仓状态（与 grid_signal 一致：假设自 2024-01 起按纪律执行）

为什么必须带持仓状态：离场条件（收盘>中轨 或 RSI>退出线）在多数日子都成立，
只对持仓者有意义。此前这里只看指标不看持仓，空仓时也天天推「卖出·建议清仓」——
2025-10~2026-11 的 250 个交易日里推了 178 天，模型真正持仓该卖的只有 6 天。
均值回归每次离场后状态即归零，持仓状态与重放起点几乎无关。
"""
import datetime
import os
import sys

import backtrader as bt

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT_ROOT)
sys.path.insert(0, os.path.join(PROJECT_ROOT, 'em-backtrader'))

from crawler.db.database import query_prices
from backtests.mean_reversion import MeanReversionStrategy  # type: ignore


CONFIGS = [
    {
        'ticker': '601398.SH', 'name': '工商银行',
        'bb_period': 15, 'bb_devfactor': 1.8,
        'rsi_period': 10, 'rsi_oversold': 35, 'rsi_exit': 50,
        'trend_filter': True, 'trend_period': 200,
    },
    {
        'ticker': '600036.SH', 'name': '招商银行',
        'bb_period': 20, 'bb_devfactor': 1.8,
        'rsi_period': 10, 'rsi_oversold': 35, 'rsi_exit': 50,
        'trend_filter': False, 'trend_period': 200,
    },
]

# 每个标的买入分配的资金（人民币）；把信号换算成建议股数用。改这里即可调整。
CAPITAL_PER_POSITION = 80000


def _suggest_lots(capital: float, price: float):
    """按资金与价格估算 A 股建议买入股数（向下取整到 100 股的整手）。

    返回 (shares, lots, cost)；资金不足 1 手时 shares=0。
    """
    if price <= 0:
        return 0, 0, 0.0
    lots = int(capital // price) // 100
    shares = lots * 100
    return shares, lots, shares * price


class SignalReporter(MeanReversionStrategy):
    """子类化：策略照常交易，每根 bar 记录指标、模型持仓与当根的决定。

    快照每次覆盖，跑完后留下的就是最后一根 bar 的状态。
    action 取自策略自己下的单（buy/sell/None），不在这里重写一遍入场/离场判断。
    """
    snapshot = None

    def __init__(self):
        super().__init__()
        self._entry_date = None

    def next(self):
        in_pos = bool(self.position)
        if not in_pos:
            self._entry_date = None
        elif self._entry_date is None:
            self._entry_date = self.data.datetime.date(0)    # 买单成交（建仓）当日
        pending = self.order is not None
        super().next()                                       # 按回测规则照常下单
        placed = self.order if not pending else None
        self.__class__.snapshot = {
            'date': self.data.datetime.date(0).isoformat(),
            'close': float(self.dataclose[0]),
            'bb_low': float(self.bb.lines.bot[0]),
            'bb_mid': float(self.bb.lines.mid[0]),
            'rsi': float(self.rsi[0]),
            'trend_ma': float(self.trend_ma[0]) if self.trend_ma is not None else None,
            'in_pos': in_pos,
            'entry_date': self._entry_date.isoformat() if in_pos else None,
            'entry_price': float(self.buyprice) if in_pos and self.buyprice else None,
            'action': None if placed is None else ('buy' if placed.isbuy() else 'sell'),
        }


def get_snapshot(cfg: dict) -> dict:
    df = query_prices(cfg['ticker'], start='2024-01-01', interval='1d')
    if df is None or df.empty:
        return None

    cerebro = bt.Cerebro(stdstats=False)
    data = bt.feeds.PandasData(
        dataname=df,
        fromdate=datetime.datetime(2024, 1, 1),
        todate=datetime.datetime.now() + datetime.timedelta(days=1),
    )
    cerebro.adddata(data)
    cerebro.addstrategy(
        SignalReporter,
        bb_period=cfg['bb_period'], bb_devfactor=cfg['bb_devfactor'],
        rsi_period=cfg['rsi_period'], rsi_oversold=cfg['rsi_oversold'],
        rsi_exit=cfg['rsi_exit'],
        trend_filter=cfg['trend_filter'], trend_period=cfg['trend_period'],
    )

    import contextlib
    import io
    with contextlib.redirect_stdout(io.StringIO()):
        cerebro.run()
    return SignalReporter.snapshot


def compute_signals() -> list:
    """对每个配置标的算最新信号，返回列表供 CLI / 通知层消费。"""
    results = []
    for cfg in CONFIGS:
        snap = get_snapshot(cfg)
        if snap is None:
            results.append({'cfg': cfg, 'snapshot': None})
            continue
        # 买入只可能发生在空仓时、卖出只可能发生在持仓时——由策略自身的状态机保证
        results.append({'cfg': cfg, 'snapshot': snap,
                        'enter': snap['action'] == 'buy',
                        'exit': snap['action'] == 'sell',
                        'in_pos': snap['in_pos']})
    return results


def format_telegram(results: list) -> str:
    """构造 HTML 格式的 Telegram 推送文本。

    按模型持仓分两种：空仓报「距买入」（触发时给建议股数），持仓报建仓价与
    「距离场」（触发时建议清仓）。只报当下适用的那一侧——空仓时的离场距离、
    持仓时的入场距离都是每天照抄、对决策无用的内容。
    """
    lines = ['<b>📊 A 股均值回归信号</b>']
    any_date = next((r['snapshot']['date'] for r in results if r['snapshot']), '—')
    lines.append(f'信号日：{any_date}　单标的资金 ¥{CAPITAL_PER_POSITION:,.0f}')

    for r in results:
        cfg = r['cfg']
        snap = r['snapshot']
        if snap is None:
            lines.append(f"\n• <b>{cfg['ticker']}</b> {cfg['name']}：无数据")
            continue
        c = snap['close']
        bb_lo = snap['bb_low']
        bb_md = snap['bb_mid']
        rv = snap['rsi']
        ma = snap['trend_ma']
        enter, exit_, in_pos = r['enter'], r['exit'], r['in_pos']
        oversold = cfg['rsi_oversold']
        rsi_exit = cfg['rsi_exit']

        if enter:
            badge = '🟢 <b>买入</b>'
        elif exit_:
            badge = '🔴 <b>卖出</b>'
        else:
            badge = '🟡 持有' if in_pos else '⚪ 观望'

        lines.append(f"\n{badge}  <code>{cfg['ticker']}</code> {cfg['name']}")
        lines.append(f"  收盘 {c:.3f} | 下轨 {bb_lo:.3f} | 中轨 {bb_md:.3f} | RSI {rv:.1f}"
                     + (f' | MA200 {ma:.3f}' if ma is not None else ''))

        if in_pos:
            ep = snap['entry_price']
            pnl = f'（{(c / ep - 1) * 100:+.1f}%）' if ep else ''
            lines.append(f"  模型持仓：{snap['entry_date']} 建仓"
                         + (f' @{ep:.3f}' if ep else '') + pnl)
            if exit_:
                lines.append("  👉 触发离场，建议<b>清仓</b>（卖出全部持仓）")
            else:
                e_mid = f'距中轨 +{(bb_md - c) / c * 100:.1f}%'
                e_rsi = f'RSI距退出 {rsi_exit - rv:.1f}'
                lines.append(f"  距离场：{e_mid} 或 {e_rsi}")
            continue

        # 空仓：离买入触发还差多少（破下轨 + 超卖 + 可选趋势过滤）
        d_band = '破下轨✓' if c < bb_lo else f'需跌{(c - bb_lo) / c * 100:.1f}%破下轨'
        d_rsi = (f'RSI超卖✓(&lt;{oversold})' if rv < oversold
                 else f'RSI需再降{rv - oversold:.1f}(&lt;{oversold})')
        entry_parts = [d_band, d_rsi]
        if cfg['trend_filter'] and ma is not None:
            entry_parts.append('趋势✓(&gt;MA200)' if c > ma else '趋势✗(在MA200下,拦截)')
        lines.append('  距买入：' + ' · '.join(entry_parts))

        if enter:
            shares, lots, cost = _suggest_lots(CAPITAL_PER_POSITION, c)
            if shares > 0:
                lines.append(f"  👉 建议买入 <b>{shares:,} 股（{lots} 手）</b> ≈ ¥{cost:,.0f}")
            else:
                lines.append(f"  👉 资金不足 1 手（1 手需 ≈ ¥{c * 100:,.0f}）")

    lines.append('\n<i>持仓为模型自 2024-01 起按纪律执行的状态；实际持仓不同时以实际为准。</i>')
    return '\n'.join(lines)


def main():
    import argparse
    parser = argparse.ArgumentParser(description='A 股均值回归信号生成器')
    parser.add_argument('--notify', action='store_true', help='将信号通过 Telegram 推送')
    args = parser.parse_args()

    results = compute_signals()

    print(f'\n{"="*70}\n  策略信号（backtrader 真实指标）\n{"="*70}')
    for r in results:
        cfg, snap = r['cfg'], r['snapshot']
        if snap is None:
            print(f"\n  {cfg['ticker']} {cfg['name']}：无数据")
            continue
        c, bb_lo, bb_md, rv, ma = snap['close'], snap['bb_low'], snap['bb_mid'], snap['rsi'], snap['trend_ma']
        print(f"\n  {cfg['ticker']} {cfg['name']}   信号日: {snap['date']}")
        print(f"  收盘 {c:.3f}  |  BB 下轨 {bb_lo:.3f}（距 {(c - bb_lo) / bb_lo * 100:+.2f}%）"
              f"  |  BB 中轨 {bb_md:.3f}（距 {(c - bb_md) / bb_md * 100:+.2f}%）")
        print(f"  RSI({cfg['rsi_period']}) {rv:.1f}  超卖线 {cfg['rsi_oversold']}  退出线 {cfg['rsi_exit']}", end='')
        print(f"  |  MA{cfg['trend_period']} {ma:.3f}（close {'>' if c > ma else '<='} MA）" if ma is not None else '')
        if r['in_pos']:
            print(f"    >>> 模型持仓（{snap['entry_date']} 建仓）："
                  f"{'【卖出】' if r['exit'] else '【继续持有】'}")
        else:
            print(f"    >>> 模型空仓：{'【买入】' if r['enter'] else '【观望】'}")

    if args.notify:
        from utils.notifier import send_message
        text = format_telegram(results)
        ok = send_message(text, parse_mode='HTML')
        print(f"\n[Telegram] 推送 {'成功' if ok else '失败（见日志）'}")


if __name__ == '__main__':
    main()
