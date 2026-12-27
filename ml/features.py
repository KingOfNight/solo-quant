"""ML 特征工程：OHLCV + 波动率指数 + 市场情绪 → 次日方向二分类样本。

build_dataset(ticker, start, end) 返回 DataFrame：
- index: datetime (date string, 当日收盘对齐)
- 特征列: 见 FEATURE_COLS
- label: 1 if close[t+1] / close[t] > 1 else 0
- next_ret: T→T+1 的真实收益（评估用，不参与训练）

特征构造原则：所有特征只能用 ≤ t 日的信息，避免泄漏。label/next_ret 用 t+1，行末会被 dropna 截断。
"""
import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from crawler.db.database import (
    query_prices, query_market_indices, query_market_sentiment,
)


FEATURE_COLS = [
    # OHLCV 衍生
    'ret_1d', 'ret_5d', 'ret_20d',
    'vol_20d',
    'rsi_14',
    'volume_z_20',
    'range_pct',
    # 波动率指数
    'vix_close', 'vix_chg_1d', 'vix_chg_5d',
    'vvix_close',
    'skew_close',
    'vix_vvix_ratio',
    # 情绪
    'fg', 'fg_chg_1d', 'fg_5d_mean',
]


def _rsi(close: pd.Series, period: int = 14) -> pd.Series:
    delta = close.diff()
    up = delta.clip(lower=0).rolling(period).mean()
    down = (-delta.clip(upper=0)).rolling(period).mean()
    rs = up / down.replace(0, np.nan)
    return 100 - 100 / (1 + rs)


def _price_features(df: pd.DataFrame) -> pd.DataFrame:
    out = pd.DataFrame(index=df.index)
    close = df['close']
    ret_1d = close.pct_change()
    out['ret_1d'] = ret_1d
    out['ret_5d'] = close.pct_change(5)
    out['ret_20d'] = close.pct_change(20)
    out['vol_20d'] = ret_1d.rolling(20).std()
    out['rsi_14'] = _rsi(close, 14)
    vol = df['volume'].astype(float)
    vol_mean = vol.rolling(20).mean()
    vol_std = vol.rolling(20).std().replace(0, np.nan)
    out['volume_z_20'] = (vol - vol_mean) / vol_std
    out['range_pct'] = (df['high'] - df['low']) / close
    return out


def _vol_index_features(start: str, end: str) -> pd.DataFrame:
    vix = query_market_indices('^VIX', start=start, end=end)[['close']].rename(columns={'close': 'vix_close'})
    vvix = query_market_indices('^VVIX', start=start, end=end)[['close']].rename(columns={'close': 'vvix_close'})
    skew = query_market_indices('^SKEW', start=start, end=end)[['close']].rename(columns={'close': 'skew_close'})
    out = vix.join(vvix, how='outer').join(skew, how='outer').sort_index()
    out['vix_chg_1d'] = out['vix_close'].pct_change()
    out['vix_chg_5d'] = out['vix_close'].pct_change(5)
    out['vix_vvix_ratio'] = out['vix_close'] / out['vvix_close']
    return out


def _sentiment_features(start: str, end: str) -> pd.DataFrame:
    fg = query_market_sentiment('CNN_FEAR_GREED', start=start, end=end)
    if fg.empty:
        return pd.DataFrame(columns=['fg', 'fg_chg_1d', 'fg_5d_mean'])
    # F&G 时间戳实测与次日收益强相关（corr ≈ 0.58），与当日仅 0.012。
    # CNN 快照很可能含次日盘前信息，整体后移 1 个发布日避免泄漏。
    fg_shifted = fg['value'].shift(1)
    out = pd.DataFrame(index=fg.index)
    out['fg'] = fg_shifted
    out['fg_chg_1d'] = fg_shifted.diff()
    out['fg_5d_mean'] = fg_shifted.rolling(5).mean()
    return out


def build_dataset(ticker: str, start: str, end: str,
                  interval: str = '1d') -> pd.DataFrame:
    """组装训练样本。返回的 DataFrame 已按时间排序，并去掉因 rolling/lookahead 导致的 NaN 行。"""
    prices = query_prices(ticker, start=start, end=end, interval=interval)
    if prices.empty:
        raise ValueError(f'no price data for {ticker} {start}~{end}')

    feats = _price_features(prices)
    vol_idx = _vol_index_features(start, end)
    senti = _sentiment_features(start, end)

    feats.index = feats.index.astype(str).str[:10]
    vol_idx.index = vol_idx.index.astype(str).str[:10]
    senti.index = senti.index.astype(str).str[:10]

    df = feats.join(vol_idx, how='left').join(senti, how='left')
    df = df.ffill(limit=2)

    close = prices['close']
    close.index = close.index.astype(str).str[:10]
    next_ret = close.shift(-1) / close - 1
    df['next_ret'] = next_ret
    df['label'] = (df['next_ret'] > 0).astype(int)

    df = df.dropna(subset=FEATURE_COLS + ['next_ret'])
    return df[FEATURE_COLS + ['next_ret', 'label']]


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument('--ticker', default='SPY')
    parser.add_argument('--start', default='2021-01-01')
    parser.add_argument('--end', default='2026-06-01')
    args = parser.parse_args()

    df = build_dataset(args.ticker, args.start, args.end)
    print(f'{args.ticker}: {len(df)} rows, span {df.index.min()} → {df.index.max()}')
    print(df.head().to_string())
    print('label balance:', df['label'].value_counts(normalize=True).round(3).to_dict())
