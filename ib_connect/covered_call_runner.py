"""Covered Call 干跑/执行扫描器（默认仅打印计划，不下单）。

用法：
    python ib_connect/covered_call_runner.py --acct <账户号> --account live --ib-client-id 13
    python ib_connect/covered_call_runner.py --acct <账户号> --account live --ib-client-id 13 \
        --symbols IONQ,RGTI --dte 30 --target-delta 0.30 --otm-pct 0.10

不传 --execute 时只打印 SELL TO OPEN 计划；传 --execute 才真正下 LIMIT 单（mid-1tick）。
"""
import argparse
import datetime
import logging
import os
import sys
from typing import List

from ibapi.contract import Contract

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ib_connect.client import IBClient, make_contract
from ib_connect.config import add_ib_args, config_from_args

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                'em-backtrader'))
from strategies.covered_call import (
    pick_expiry, pick_strike_by_otm,
    candidate_strikes_around, pick_strike_by_delta,
)

logger = logging.getLogger(__name__)


def make_option_contract(symbol: str, expiry: str, strike: float,
                         right: str = 'C', exchange: str = 'SMART') -> Contract:
    c = Contract()
    c.symbol = symbol
    c.secType = 'OPT'
    c.exchange = exchange
    c.currency = 'USD'
    c.lastTradeDateOrContractMonth = expiry
    c.strike = float(strike)
    c.right = right
    c.multiplier = '100'
    return c


def _first_price(quote: dict, *keys) -> float:
    for k in keys:
        v = quote.get(k)
        if v is not None and v > 0:
            return v
    return None


def scan_one(client: IBClient, acct_id: str, symbol: str,
             dte: int, otm_pct: float, target_delta: float,
             use_delta: bool, execute: bool) -> None:
    positions = client.get_positions(acct_id)
    pos_map = {p['symbol']: int(p['position']) for p in positions if p['secType'] == 'STK'}
    shares = pos_map.get(symbol, 0)
    if shares < 100:
        logger.info('%s: 持仓 %d 股 < 100，跳过', symbol, shares)
        return
    n_contracts = shares // 100
    logger.info('%s: 持仓 %d 股 → 可挂 %d 张 Covered Call', symbol, shares, n_contracts)

    # 现价：优先 reqMktData，失败降级到最近 1d 历史 bar
    stk = make_contract(symbol)
    spot_quote = client.get_market_data(stk, timeout=4)
    spot = _first_price(spot_quote, 'LAST', 'DELAYED_LAST', 'CLOSE', 'DELAYED_CLOSE')
    if spot is None:
        bars = client.get_historical_bars(stk, duration='5 D', bar_size='1 day')
        if bars is not None and not bars.empty:
            spot = float(bars.iloc[-1]['close'])
            logger.info('%s: 行情订阅不足，回退到最近收盘价 $%.4f', symbol, spot)
    if spot is None:
        logger.warning('%s: 无现价（行情订阅不足且历史拉取失败），跳过', symbol)
        return
    logger.info('%s: 现价 ≈ $%.4f', symbol, spot)

    # 期权链
    chain = client.get_option_chain(symbol)
    if not chain:
        logger.warning('%s: 期权链为空（账户可能未开通期权权限）', symbol)
        return
    smart = next((c for c in chain if c['exchange'] == 'SMART'), chain[0])
    expiry = pick_expiry(smart['expirations'], target_dte=dte)
    if expiry is None:
        logger.warning('%s: 无可用到期日', symbol)
        return
    days = (datetime.datetime.strptime(expiry, '%Y%m%d').date() - datetime.date.today()).days
    logger.info('%s: 选定到期日 %s（DTE=%d）', symbol, expiry, days)

    # 选行权价：优先 delta，缺数据降级 OTM%
    strike = None
    delta_used = None
    if use_delta:
        cand = candidate_strikes_around(spot, smart['strikes'], window_pct=0.30)
        logger.info('%s: 在 %d 个 OTM 候选 strike 上查 delta…', symbol, len(cand))
        strike_deltas = []
        for s in cand:
            opt = make_option_contract(symbol, expiry, s)
            q = client.get_option_quote(opt)
            d = q.get('delta')
            strike_deltas.append((s, d))
            logger.debug('  $%.2f delta=%s', s, f'{d:.3f}' if d is not None else 'n/a')
        strike = pick_strike_by_delta(strike_deltas, target_delta=target_delta)
        if strike is not None:
            delta_used = next((d for s, d in strike_deltas if s == strike), None)
            logger.info('%s: 按 delta=%.2f 选中行权价 $%.2f（实际 delta=%s）',
                        symbol, target_delta, strike,
                        f'{delta_used:.3f}' if delta_used is not None else 'n/a')

    if strike is None:
        strike = pick_strike_by_otm(spot, smart['strikes'], target_otm_pct=otm_pct)
        logger.info('%s: 按 OTM%% 选中行权价 $%.2f（OTM %.1f%%）',
                    symbol, strike, (strike / spot - 1) * 100)

    # 拉一遍最终合约报价
    opt = make_option_contract(symbol, expiry, strike)
    q = client.get_option_quote(opt)
    bid = _first_price(q, 'BID', 'DELAYED_BID')
    ask = _first_price(q, 'ASK', 'DELAYED_ASK')
    last = _first_price(q, 'LAST', 'DELAYED_LAST', 'CLOSE')
    iv = q.get('impliedVol')
    delta = q.get('delta')
    mid = (bid + ask) / 2 if (bid and ask) else last

    logger.info('=' * 64)
    logger.info('%s Covered Call 候选方案', symbol)
    logger.info('  合约: %s %s $%.2f Call (×%d)', symbol, expiry, strike, n_contracts)
    logger.info('  Bid/Ask/Last: %s / %s / %s',
                f'${bid:.2f}' if bid else '-',
                f'${ask:.2f}' if ask else '-',
                f'${last:.2f}' if last else '-')
    logger.info('  IV: %s   Delta: %s',
                f'{iv*100:.1f}%' if iv else 'n/a',
                f'{delta:.3f}' if delta is not None else 'n/a')
    if mid:
        prem = mid * 100 * n_contracts
        ann = (mid / spot) * (365 / max(days, 1)) * 100
        logger.info('  权利金估算: ~$%.2f（年化收益 ≈ %.1f%%）', prem, ann)
    logger.info('  动作: SELL TO OPEN  %d × %s %s %.2f C  @ %s',
                n_contracts, symbol, expiry, strike,
                'LMT' if mid else 'MKT')
    logger.info('=' * 64)

    if execute:
        if mid is None:
            logger.error('%s: 无法估算 mid 价，拒绝执行', symbol)
            return
        # 限价稍优于 mid（卖方挂高一点等成交，IB tickSize 一般 0.05，IONQ <$3 是 0.05/0.01）
        tick = 0.05 if mid >= 3 else 0.01
        lmt = round(mid + tick, 2)
        logger.warning('%s: ⚠️ 真实下单 SELL TO OPEN %d × %.2fC @ LMT $%.2f',
                       symbol, n_contracts, strike, lmt)
        oid = client.place_order(opt, 'SELL', n_contracts, order_type='LMT', price=lmt)
        logger.info('%s: 已提交订单 orderId=%d', symbol, oid)
    else:
        logger.info('（dry-run，未下单。如需执行加 --execute）')


def main():
    logging.basicConfig(level=logging.INFO,
                        format='%(asctime)s [%(levelname)s] %(name)s - %(message)s',
                        datefmt='%Y-%m-%d %H:%M:%S')
    parser = argparse.ArgumentParser(description='Covered Call 干跑/执行扫描器')
    parser.add_argument('--acct', required=True, help='IB 账户 ID')
    parser.add_argument('--symbols', default='IONQ', help='逗号分隔标的（默认 IONQ）')
    parser.add_argument('--dte', type=int, default=30, help='目标到期天数（默认 30）')
    parser.add_argument('--otm-pct', type=float, default=0.10,
                        help='OTM 比例（delta 不可用时降级，默认 0.10）')
    parser.add_argument('--target-delta', type=float, default=0.30,
                        help='目标 |delta|（默认 0.30）')
    parser.add_argument('--no-delta', action='store_true',
                        help='跳过 delta 查询，仅用 OTM%% 选 strike（更快）')
    parser.add_argument('--execute', action='store_true',
                        help='⚠️ 真实下 SELL TO OPEN 限价单，否则仅打印计划')
    add_ib_args(parser)
    args = parser.parse_args()

    cfg = config_from_args(args)
    logger.info('IB 连接配置：%s', cfg.describe())

    client = IBClient(cfg.host, cfg.port, cfg.client_id)
    if not client.start():
        logger.error('连接 IB 失败')
        sys.exit(1)
    try:
        for sym in [s.strip() for s in args.symbols.split(',') if s.strip()]:
            try:
                scan_one(client, args.acct, sym,
                         dte=args.dte, otm_pct=args.otm_pct,
                         target_delta=args.target_delta,
                         use_delta=not args.no_delta,
                         execute=args.execute)
            except Exception:
                logger.exception('%s: 扫描失败', sym)
    finally:
        client.stop()


if __name__ == '__main__':
    main()
