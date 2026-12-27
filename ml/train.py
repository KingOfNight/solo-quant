"""LightGBM 二分类训练：用 ml.features 的 dataset 预测 T+1 涨跌。

时间序列切分（不打乱）：前 split_ratio 训练，后段验证。
保存：ml/models/{ticker}.pkl  内含 model + feature_cols + meta（训练区间/分数）。
"""
import argparse
import os
import pickle
import sys

import lightgbm as lgb
import numpy as np
import pandas as pd
from sklearn.metrics import accuracy_score, roc_auc_score

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ml.features import FEATURE_COLS, build_dataset


MODEL_DIR = os.path.join(os.path.dirname(__file__), 'models')


def time_split(df: pd.DataFrame, split_ratio: float = 0.8):
    n = len(df)
    cut = int(n * split_ratio)
    return df.iloc[:cut], df.iloc[cut:]


def train(ticker: str, start: str, end: str,
          split_ratio: float = 0.8,
          num_leaves: int = 31, learning_rate: float = 0.05,
          n_estimators: int = 400, min_data_in_leaf: int = 30) -> dict:
    df = build_dataset(ticker, start, end)
    train_df, valid_df = time_split(df, split_ratio)
    X_tr, y_tr = train_df[FEATURE_COLS], train_df['label']
    X_va, y_va = valid_df[FEATURE_COLS], valid_df['label']

    model = lgb.LGBMClassifier(
        objective='binary',
        num_leaves=num_leaves,
        learning_rate=learning_rate,
        n_estimators=n_estimators,
        min_data_in_leaf=min_data_in_leaf,
        verbose=-1,
    )
    model.fit(X_tr, y_tr, eval_set=[(X_va, y_va)],
              callbacks=[lgb.early_stopping(40, verbose=False)])

    p_tr = model.predict_proba(X_tr)[:, 1]
    p_va = model.predict_proba(X_va)[:, 1]
    metrics = {
        'train_auc': float(roc_auc_score(y_tr, p_tr)),
        'valid_auc': float(roc_auc_score(y_va, p_va)),
        'train_acc': float(accuracy_score(y_tr, (p_tr > 0.5).astype(int))),
        'valid_acc': float(accuracy_score(y_va, (p_va > 0.5).astype(int))),
        'valid_baseline': float(max(y_va.mean(), 1 - y_va.mean())),
        'n_train': len(train_df),
        'n_valid': len(valid_df),
        'train_span': f'{train_df.index.min()} → {train_df.index.max()}',
        'valid_span': f'{valid_df.index.min()} → {valid_df.index.max()}',
    }

    imp = pd.Series(model.feature_importances_, index=FEATURE_COLS).sort_values(ascending=False)

    os.makedirs(MODEL_DIR, exist_ok=True)
    path = os.path.join(MODEL_DIR, f'{ticker}.pkl')
    with open(path, 'wb') as f:
        pickle.dump({
            'model': model,
            'feature_cols': FEATURE_COLS,
            'ticker': ticker,
            'train_start': start, 'train_end': end,
            'split_ratio': split_ratio,
            'metrics': metrics,
            'feature_importance': imp.to_dict(),
        }, f)

    return {'path': path, 'metrics': metrics, 'importance': imp}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--ticker', default='SPY')
    parser.add_argument('--start', default='2021-01-01')
    parser.add_argument('--end', default='2026-06-01')
    parser.add_argument('--split-ratio', type=float, default=0.8)
    parser.add_argument('--num-leaves', type=int, default=31)
    parser.add_argument('--learning-rate', type=float, default=0.05)
    parser.add_argument('--n-estimators', type=int, default=400)
    args = parser.parse_args()

    res = train(args.ticker, args.start, args.end,
                split_ratio=args.split_ratio,
                num_leaves=args.num_leaves,
                learning_rate=args.learning_rate,
                n_estimators=args.n_estimators)
    m = res['metrics']
    print(f"\n=== {args.ticker} LightGBM ===")
    print(f"train: {m['n_train']} rows ({m['train_span']})")
    print(f"valid: {m['n_valid']} rows ({m['valid_span']})")
    print(f"train AUC={m['train_auc']:.4f}  acc={m['train_acc']:.4f}")
    print(f"valid AUC={m['valid_auc']:.4f}  acc={m['valid_acc']:.4f}  baseline={m['valid_baseline']:.4f}")
    print(f"\nTop features:")
    print(res['importance'].head(10).to_string())
    print(f"\nmodel saved → {res['path']}")


if __name__ == '__main__':
    main()
