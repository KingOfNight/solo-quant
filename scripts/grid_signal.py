"""深跌网格 补/卖档 到价信号生成器（A 股，日线）。

复用 strategies/deep_grid.py 的纯逻辑，在收盘价序列上重放网格状态机，得到"进入
今日前"的参考价与持仓档数，再用今日收盘判定：是否触发补一档 / 卖一档，并给出到价
距离与建议股数。与回测同一套函数 → 信号与回测口径一致。

网格是路径依赖的：参考价/持仓档取决于从哪天开始按纪律执行。这里按 CONFIGS 里的
`start` 重放（默认覆盖近一轮银行行情），报告的是"若自 start 起纪律执行"的模型状态；
可据实际持仓自行调整 start。真正可直接照做的是触发价与到价距离。
"""
import os
import sys

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT_ROOT)
sys.path.insert(0, os.path.join(PROJECT_ROOT, 'em-backtrader'))

from crawler.db.database import query_prices
from strategies.deep_grid import should_buy, should_sell, next_ref_flat, step_grid  # type: ignore


# 每个标的一套网格参数。start=重放起点（决定参考价/持仓档的锚点）。
CONFIGS = [
    {'ticker': '601398.SH', 'name': '工商银行',
     'grid_step': 0.08, 'max_tranches': 10, 'lot_cash': 10000, 'start': '2024-01-01'},
    {'ticker': '600036.SH', 'name': '招商银行',
     'grid_step': 0.08, 'max_tranches': 10, 'lot_cash': 10000, 'start': '2024-01-01'},
]


def _round_lot(cash: float, price: float):
    """按金额折算 A 股建议股数，向下取整到 100 股整手。返回 (shares, cost)。"""
    if price <= 0:
        return 0, 0.0
    shares = (int(cash // price) // 100) * 100
    return shares, shares * price


def replay_state(closes, step, max_tranches, lot_cash):
    """在收盘序列上重放网格，返回处理完这些 bar 后的 (ref, lots)。

    状态推进走 strategies/deep_grid.step_grid（与回测同一状态机），仅股数
    折算注入 A 股整手规则；lots = [(entry_price, shares), ...]，LIFO。
    """
    ref, lots = None, []
    for p in closes:
        ref, lots, _ = step_grid(ref, lots, p, step, max_tranches, lot_cash,
                                 shares_fn=lambda cash, px: _round_lot(cash, px)[0])
    return ref, lots


def compute_grid_signal(cfg: dict):
    """算单标的网格信号。返回 dict（含 signal ∈ {buy,sell,watch} 与各触发价/距离）。"""
    df = query_prices(cfg['ticker'], start=cfg['start'], interval='1d')
    if df is None or df.empty or len(df) < 2:
        return {'cfg': cfg, 'snapshot': None}

    closes = [float(x) for x in df['close'].tolist()]
    step = cfg['grid_step']
    maxt = cfg['max_tranches']
    lot_cash = cfg['lot_cash']

    # 用"今日之前"的序列得到进入今日前的标准状态，再对今日收盘判定
    ref, lots = replay_state(closes[:-1], step, maxt, lot_cash)
    today = closes[-1]
    date = str(df.index[-1])[:10]
    n_lots = len(lots)
    flat = n_lots == 0

    # 空仓时参考价跟踪高点（含今日），持仓时沿用上一成交推移的参考价
    ref_eff = next_ref_flat(ref, today) if flat else ref
    buy_trigger = ref_eff * (1 - step)
    sell_trigger = ref * (1 + step)

    can_buy = today <= buy_trigger and n_lots < maxt
    can_sell = n_lots > 0 and today >= sell_trigger
    signal = 'buy' if can_buy else ('sell' if can_sell else 'watch')

    return {
        'cfg': cfg, 'snapshot': True, 'date': date, 'close': today,
        'ref': ref_eff, 'n_lots': n_lots, 'max_tranches': maxt, 'flat': flat,
        'buy_trigger': buy_trigger, 'sell_trigger': sell_trigger,
        'signal': signal,
        'buy_gap_pct': (today - buy_trigger) / today * 100,        # >0=还需下跌
        'sell_gap_pct': (sell_trigger - today) / today * 100,      # >0=还需上涨
        'lots': lots,
    }


def compute_signals() -> list:
    return [compute_grid_signal(cfg) for cfg in CONFIGS]


def format_telegram(results: list) -> str:
    lines = ['<b>🧩 深跌网格 补/卖档信号</b>']
    any_date = next((r['date'] for r in results if r.get('snapshot')), '—')
    lines.append(f'信号日：{any_date}　档距 8% · 单档 ¥1万 · 最多 10 档')

    for r in results:
        cfg = r['cfg']
        if not r.get('snapshot'):
            lines.append(f"\n• <code>{cfg['ticker']}</code> {cfg['name']}：无数据")
            continue
        c, ref = r['close'], r['ref']
        badge = ('🟢 <b>补一档</b>' if r['signal'] == 'buy'
                 else '🔴 <b>卖一档</b>' if r['signal'] == 'sell' else '⚪ 观望')
        lines.append(f"\n{badge}  <code>{cfg['ticker']}</code> {cfg['name']}")
        lines.append(f"  收盘 {c:.3f} | 参考价 {ref:.3f} | 持仓 {r['n_lots']}/{r['max_tranches']} 档")

        # 补仓侧
        if r['n_lots'] >= r['max_tranches']:
            lines.append("  补仓：已满仓（子弹打光，暂不补）")
        elif r['buy_gap_pct'] <= 0:
            sh, cost = _round_lot(cfg['lot_cash'], c)
            lines.append(f"  👉 已破补仓价 {r['buy_trigger']:.3f}，建议买入 <b>{sh:,} 股</b> ≈ ¥{cost:,.0f}")
        else:
            lines.append(f"  距补仓：需再跌 {r['buy_gap_pct']:.1f}% 到 {r['buy_trigger']:.3f}")

        # 卖出侧（仅持仓时有意义）
        if r['n_lots'] > 0:
            if r['sell_gap_pct'] <= 0:
                ep, sh = r['lots'][-1]
                lines.append(f"  👉 已破卖出价 {r['sell_trigger']:.3f}，建议卖出最近一档 <b>{sh:,} 股</b>（成本 {ep:.3f}）")
            else:
                lines.append(f"  距卖出：需再涨 {r['sell_gap_pct']:.1f}% 到 {r['sell_trigger']:.3f}")

    lines.append('\n<i>模型状态假设自各标的 start 起按纪律执行；触发价/距离可直接参考。</i>')
    return '\n'.join(lines)


def main():
    import argparse
    parser = argparse.ArgumentParser(description='深跌网格 补/卖档信号生成器')
    parser.add_argument('--notify', action='store_true', help='通过 Telegram 推送')
    args = parser.parse_args()

    results = compute_signals()
    print(f'\n{"="*70}\n  深跌网格 补/卖档信号\n{"="*70}')
    for r in results:
        cfg = r['cfg']
        if not r.get('snapshot'):
            print(f"\n  {cfg['ticker']} {cfg['name']}：无数据")
            continue
        print(f"\n  {cfg['ticker']} {cfg['name']}   信号日: {r['date']}   信号: "
              f"{ {'buy':'补一档','sell':'卖一档','watch':'观望'}[r['signal']] }")
        print(f"  收盘 {r['close']:.3f} | 参考价 {r['ref']:.3f} | 持仓 {r['n_lots']}/{r['max_tranches']} 档")
        print(f"  补仓价 {r['buy_trigger']:.3f}（距 {r['buy_gap_pct']:+.1f}%）"
              f" | 卖出价 {r['sell_trigger']:.3f}（距 {r['sell_gap_pct']:+.1f}%）")

    if args.notify:
        from utils.notifier import send_message
        ok = send_message(format_telegram(results), parse_mode='HTML')
        print(f"\n[Telegram] 推送 {'成功' if ok else '失败（见日志）'}")


if __name__ == '__main__':
    main()
