"""市场指数与情绪指标的标的集合定义。

- VOLATILITY_INDICES：带 OHLC 的波动率/尾部风险指数，走 yfinance，写入 market_indices 表
- SENTIMENT_INDICATORS：标量情绪指标，各自有独立源，写入 market_sentiment 表
"""

VOLATILITY_INDICES = ('^VIX', '^VVIX', '^SKEW')

SENTIMENT_INDICATORS = ('CNN_FEAR_GREED',)
