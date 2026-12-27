from crawler.sources.base import BaseSource
from crawler.sources.yfinance_source import YFinanceSource
from crawler.sources.ib_source import IBSource
from crawler.sources.cnn_fear_greed_source import CNNFearGreedSource
from crawler.sources.akshare_source import AkshareSource


def get_source(name: str) -> BaseSource:
    if name == 'yfinance':
        return YFinanceSource()
    if name == 'ib':
        return IBSource()
    if name == 'cnn_fear_greed':
        return CNNFearGreedSource()
    if name == 'akshare':
        return AkshareSource()
    raise ValueError(f'未知数据源：{name}，可选：yfinance, ib, cnn_fear_greed, akshare')
