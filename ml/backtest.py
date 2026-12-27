"""ML 信号回测：加载训练好的 LightGBM 模型 → backtrader 跑长仓。

策略逻辑：
- 每个交易日收盘后，用 ≤ t 日的特征向量预测 P(up T+1)。
- P > prob_long 且空仓 → 次日开盘满仓做多。
- P < prob_exit 且持仓 → 次日开盘平仓。
- 介于两者之间 → 维持原状态（hysteresis，避免抖动）。

回测特地用 ml.features.build_dataset 重算特征，保证训练/回测的特征定义一致。
"""
import argparse
import datetime
import os
import pickle
import sys
from typing import Dict

import backtrader as bt
import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ml.features import build_dataset


MODEL_DIR = os.path.join(os.path.dirname(__file__), 'models')


class MLSignalStrategy(bt.Strategy):
    params = (
        ('signals', None),       # {date_str: P(up)}
        ('prob_long', 0.55),
        ('prob_exit', 0.45),
    )

    def __init__(self):
        self.signals: Dict[str, float] = self.p.signals or {}
        self.n_long = 0
        self.n_exit = 0

    def next(self):
        date_str = self.datas[0].datetime.date(0).isoformat()
        p = self.signals.get(date_str)
        if p is None:
            return
        pos = self.position.size
        if pos == 0 and p > self.p.prob_long:
            self.order_target_percent(target=0.95)
            self.n_long += 1
        elif pos > 0 and p < self.p.prob_exit:
            self.close()
            self.n_exit += 1

    def stop(self):
        print(f'[strategy] long entries={self.n_long}  exits={self.n_exit}')


def run_backtest(ticker: str, model_path: str,
                 start: str, end: str,
                 cash: float = 100000.0, commission: float = 0.0005,
                 prob_long: float = 0.55, prob_exit: float = 0.45):
    with open(model_path, 'rb') as f:
        bundle = pickle.load(f)
    model = bundle['model']
    feat_cols = bundle['feature_cols']

    df = build_dataset(ticker, start, end)
    proba = model.predict_proba(df[feat_cols])[:, 1]
    signals = dict(zip(df.index.astype(str), proba.astype(float)))

    sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(__file__))))
    from crawler.db.database import query_prices
    prices = query_prices(ticker, start=start, end=end, interval='1d')
    prices.index = pd.to_datetime(prices.index)

    cerebro = bt.Cerebro()
    data = bt.feeds.PandasData(dataname=prices)
    cerebro.adddata(data)
    cerebro.addstrategy(MLSignalStrategy,
                        signals=signals,
                        prob_long=prob_long,
                        prob_exit=prob_exit)
    cerebro.broker.setcash(cash)
    cerebro.broker.setcommission(commission=commission)
    cerebro.addanalyzer(bt.analyzers.SharpeRatio, _name='sharpe',
                        timeframe=bt.TimeFrame.Days, annualize=True)
    cerebro.addanalyzer(bt.analyzers.DrawDown, _name='dd')
    cerebro.addanalyzer(bt.analyzers.TradeAnalyzer, _name='trades')

    print(f'Backtest {ticker}  {start} → {end}  cash=${cash:,.0f}  comm={commission*100:.2f}%')
    print(f'thresholds: long>{prob_long}, exit<{prob_exit}')
    start_val = cerebro.broker.getvalue()
    res = cerebro.run()[0]
    end_val = cerebro.broker.getvalue()

    bh_start = prices['close'].iloc[0]
    bh_end = prices['close'].iloc[-1]
    bh_ret = bh_end / bh_start - 1

    sharpe = res.analyzers.sharpe.get_analysis().get('sharperatio')
    dd = res.analyzers.dd.get_analysis()
    ta = res.analyzers.trades.get_analysis()

    print('\n=== Backtest Result ===')
    print(f'  start cash       : ${start_val:,.2f}')
    print(f'  end value        : ${end_val:,.2f}')
    print(f'  total return     : {(end_val/start_val-1)*100:.2f}%')
    print(f'  buy & hold       : {bh_ret*100:.2f}%')
    print(f'  excess vs B&H    : {((end_val/start_val-1) - bh_ret)*100:.2f}%')
    print(f'  sharpe (annual)  : {sharpe:.3f}' if sharpe is not None else '  sharpe: N/A')
    print(f'  max drawdown     : {dd.get("max",{}).get("drawdown",0):.2f}%')
    print(f'  trades closed    : {ta.get("total",{}).get("closed",0)}')
    print(f'  win rate         : {ta.get("won",{}).get("total",0)}/{ta.get("total",{}).get("closed",0)}')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--ticker', default='SPY')
    parser.add_argument('--model', default=None,
                        help='默认 ml/models/{ticker}.pkl')
    parser.add_argument('--start', default='2021-01-01',
                        help='回测起点（务必落在训练 valid 区间或之后以避免过拟合）')
    parser.add_argument('--end', default='2026-06-01')
    parser.add_argument('--cash', type=float, default=100000.0)
    parser.add_argument('--commission', type=float, default=0.0005)
    parser.add_argument('--prob-long', type=float, default=0.55)
    parser.add_argument('--prob-exit', type=float, default=0.45)
    args = parser.parse_args()
    model_path = args.model or os.path.join(MODEL_DIR, f'{args.ticker}.pkl')
    if not os.path.exists(model_path):
        print(f'模型不存在：{model_path}\n请先运行：python ml/train.py --ticker {args.ticker}')
        sys.exit(1)
    run_backtest(args.ticker, model_path, args.start, args.end,
                 cash=args.cash, commission=args.commission,
                 prob_long=args.prob_long, prob_exit=args.prob_exit)


if __name__ == '__main__':
    main()
