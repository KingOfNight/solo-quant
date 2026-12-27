"""新闻文本情绪打分（VADER）。

VADER 适合短文本（标题 + 摘要），输出 compound 分数 ∈ [-1, 1]：
- compound >  0.05 → 正面
- compound < -0.05 → 负面
- 否则 → 中性

Usage:
    from crawler.common.sentiment import score
    s = score("Tesla beats earnings, stock soars")
    # {'compound': 0.6249, 'pos': 0.444, 'neg': 0.0, 'neu': 0.556}
"""
from typing import Dict

from vaderSentiment.vaderSentiment import SentimentIntensityAnalyzer

_analyzer: SentimentIntensityAnalyzer = None


def _get() -> SentimentIntensityAnalyzer:
    global _analyzer
    if _analyzer is None:
        _analyzer = SentimentIntensityAnalyzer()
    return _analyzer


def score(text: str) -> Dict[str, float]:
    if not text:
        return {'compound': 0.0, 'pos': 0.0, 'neg': 0.0, 'neu': 1.0}
    return _get().polarity_scores(text)
