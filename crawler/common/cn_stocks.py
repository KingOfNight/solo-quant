"""A 股标的集合。

命名规范：`<6位代码>.<交易所后缀>`
- `.SH`：上海证券交易所（代码以 6/9 开头）
- `.SZ`：深圳证券交易所（代码以 0/3 开头）

数据库 `stock_prices.ticker` 列存储带后缀形式，与美股代码（如 `AAPL`）共存且无歧义。
适配器内部负责将 `<code>.<SH|SZ>` 剥离后缀传给 akshare 接口。
"""

CN_STOCKS = ('601398.SH', '600036.SH')

#: 固定配比策略用到的场内 ETF：国债、黄金。只采日线，分钟线没有策略在用。
CN_ETFS = ('511010.SH', '518880.SH')

#: 日线采集与新鲜度检查的范围
CN_DAILY = CN_STOCKS + CN_ETFS


def is_cn_etf(ticker: str) -> bool:
    """是否场内基金（沪市 5 开头、深市 1 开头）。行情与分红走另一套接口，股票接口取不到。"""
    code, _, exchange = ticker.partition('.')
    return (exchange, code[:1]) in {('SH', '5'), ('SZ', '1')}
