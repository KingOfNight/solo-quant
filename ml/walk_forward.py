"""Walk-forward 季度重训 + 拼接回测。

逻辑：
- 初始训练窗口：[init_train_start, init_train_end]
- 每个推理季度 q：
    * train on [init_train_start, q_start - 1]   (expanding window)
    * predict on q
- 拼接所有季度的预测概率 → 喂给 backtrader 策略

这样验证：模型在真实 OOS、随时间漂移下是否仍然有效，更贴近实盘。
"""
import argparse
import os
import sys
from typing import Dict, List, Tuple

import lightgbm as lgb
import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ml.features import FEATURE_COLS, build_dataset


def _quarter_starts(start: str, end: str) -> List[pd.Timestamp]:
    qs = pd.date_range(start=start, end=end, freq='QS')
    return list(qs)


def walk_forward(ticker: str,
                 init_train_start: str,
                 init_train_end: str,
                 oos_end: str) -> Tuple[Dict[str, float], pd.DataFrame]:
    full = build_dataset(ticker, init_train_start, oos_end)
    full.index = pd.to_datetime(full.index)

    q_starts = _quarter_starts(init_train_end, oos_end)
    q_starts = [q for q in q_starts if q > pd.Timestamp(init_train_end)]

    signals: Dict[str, float] = {}
    folds = []
    prev_end = pd.Timestamp(init_train_end)
    for q_start in q_starts:
        q_end = (q_start + pd.offsets.QuarterEnd(0)).normalize()
        if q_end > pd.Timestamp(oos_end):
            q_end = pd.Timestamp(oos_end)

        tr = full[full.index <= prev_end]
        te = full[(full.index >= q_start) & (full.index <= q_end)]
        if len(te) == 0 or len(tr) < 200:
            prev_end = q_end
            continue

        model = lgb.LGBMClassifier(
            objective='binary', num_leaves=31, learning_rate=0.05,
            n_estimators=300, min_data_in_leaf=30, verbose=-1,
        )
        model.fit(tr[FEATURE_COLS], tr['label'])
        proba = model.predict_proba(te[FEATURE_COLS])[:, 1]
        for dt, p in zip(te.index, proba):
            signals[dt.strftime('%Y-%m-%d')] = float(p)

        acc = float(((proba > 0.5).astype(int) == te['label'].values).mean())
        folds.append({
            'q_start': q_start.strftime('%Y-%m-%d'),
            'q_end':   q_end.strftime('%Y-%m-%d'),
            'n_train': len(tr),
            'n_test':  len(te),
            'acc':     round(acc, 4),
            'baseline': round(float(max(te['label'].mean(), 1 - te['label'].mean())), 4),
        })
        prev_end = q_end

    fold_df = pd.DataFrame(folds)
    return signals, fold_df


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--ticker', default='SPY')
    parser.add_argument('--init-train-start', default='2021-01-01')
    parser.add_argument('--init-train-end',   default='2024-12-31')
    parser.add_argument('--oos-end',          default='2026-06-01')
    parser.add_argument('--cash', type=float, default=100000.0)
    parser.add_argument('--commission', type=float, default=0.0005)
    parser.add_argument('--prob-long', type=float, default=0.55)
    parser.add_argument('--prob-exit', type=float, default=0.45)
    args = parser.parse_args()

    signals, fold_df = walk_forward(args.ticker,
                                    args.init_train_start,
                                    args.init_train_end,
                                    args.oos_end)
    print(f'\nWalk-forward folds ({args.ticker}):')
    print(fold_df.to_string(index=False))
    print(f'\noverall acc (mean of fold acc) = {fold_df["acc"].mean():.4f}')
    print(f'mean baseline                 = {fold_df["baseline"].mean():.4f}')

    import backtrader as bt
    from crawler.db.database import query_prices
    from ml.backtest import MLSignalStrategy

    oos_start = fold_df.iloc[0]['q_start'] if not fold_df.empty else args.init_train_end
    prices = query_prices(args.ticker, start=oos_start, end=args.oos_end, interval='1d')
    prices.index = pd.to_datetime(prices.index)

    cerebro = bt.Cerebro()
    cerebro.adddata(bt.feeds.PandasData(dataname=prices))
    cerebro.addstrategy(MLSignalStrategy, signals=signals,
                        prob_long=args.prob_long, prob_exit=args.prob_exit)
    cerebro.broker.setcash(args.cash)
    cerebro.broker.setcommission(commission=args.commission)
    cerebro.addanalyzer(bt.analyzers.SharpeRatio, _name='sharpe',
                        timeframe=bt.TimeFrame.Days, annualize=True)
    cerebro.addanalyzer(bt.analyzers.DrawDown, _name='dd')
    cerebro.addanalyzer(bt.analyzers.TradeAnalyzer, _name='trades')

    start_val = cerebro.broker.getvalue()
    res = cerebro.run()[0]
    end_val = cerebro.broker.getvalue()
    bh = prices['close'].iloc[-1] / prices['close'].iloc[0] - 1
    sh = res.analyzers.sharpe.get_analysis().get('sharperatio')
    dd = res.analyzers.dd.get_analysis()
    ta = res.analyzers.trades.get_analysis()

    print(f'\n=== Walk-forward Backtest {args.ticker}  {oos_start} → {args.oos_end} ===')
    print(f'  total return    : {(end_val/start_val-1)*100:.2f}%')
    print(f'  buy & hold      : {bh*100:.2f}%')
    print(f'  excess vs B&H   : {((end_val/start_val-1)-bh)*100:.2f}%')
    print(f'  sharpe (annual) : {sh:.3f}' if sh is not None else '  sharpe: N/A')
    print(f'  max drawdown    : {dd.get("max",{}).get("drawdown",0):.2f}%')
    print(f'  trades closed   : {ta.get("total",{}).get("closed",0)}')
    print(f'  win rate        : {ta.get("won",{}).get("total",0)}/{ta.get("total",{}).get("closed",0)}')


if __name__ == '__main__':
    main()
