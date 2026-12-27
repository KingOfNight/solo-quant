"""场内 ETF 的行情与分红（股票接口取不到，走基金接口）。不打网络：akshare 用假模块顶替。"""
import os
import sys
import types

import pandas as pd
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from crawler.common.cn_stocks import CN_DAILY, CN_ETFS, CN_STOCKS, is_cn_etf  # noqa: E402
from crawler.sources import akshare_dividend, akshare_source  # noqa: E402


@pytest.mark.parametrize('ticker,expected', [
    ('511010.SH', True), ('518880.SH', True), ('159915.SZ', True),
    ('601398.SH', False), ('600036.SH', False), ('000001.SZ', False), ('300750.SZ', False),
])
def test_is_cn_etf(ticker, expected):
    assert is_cn_etf(ticker) is expected


def test_daily_scope_covers_stocks_and_etfs():
    assert set(CN_DAILY) == set(CN_STOCKS) | set(CN_ETFS)
    assert all(map(is_cn_etf, CN_ETFS))


@pytest.fixture
def ak(monkeypatch):
    calls = []
    bars = {'open': 7.3, 'high': 7.5, 'low': 7.2, 'close': 7.4, 'volume': 1000}
    days = ['2026-12-21', '2026-12-22', '2026-12-23']

    def sina(symbol):
        calls.append('sina')
        return pd.DataFrame([{'date': d, **bars} for d in days])

    def em(symbol, period, adjust):
        calls.append('em')
        zh = {'open': '开盘', 'high': '最高', 'low': '最低', 'close': '收盘', 'volume': '成交量'}
        return pd.DataFrame([{'日期': d, **{zh[k]: v for k, v in bars.items()}} for d in days])

    fake = types.SimpleNamespace(fund_etf_hist_sina=sina, fund_etf_hist_em=em, calls=calls)
    monkeypatch.setitem(sys.modules, 'akshare', fake)
    monkeypatch.setattr(akshare_source.time, 'sleep', lambda s: None)
    return fake


def test_etf_daily_is_clipped_to_the_requested_window(ak):
    df = akshare_source.AkshareSource().download('518880.SH', '1d', '2026-12-22', '2026-12-23')
    assert list(df.index) == ['2026-12-22', '2026-12-23']
    assert list(df.columns) == akshare_source._STD_COLS


def test_no_new_bar_is_not_treated_as_a_failure(ak):
    df = akshare_source.AkshareSource().download('518880.SH', '1d', '2026-12-26', '2026-12-27')
    assert df.empty and ak.calls == ['sina']                  # 不重试、不降级


def test_falls_back_to_eastmoney_with_volume_in_the_same_unit(ak):
    def broken(symbol):
        raise ConnectionError('reset')
    ak.fund_etf_hist_sina = broken
    df = akshare_source.AkshareSource().download('518880.SH', '1d', '2026-12-23', '2026-12-23')
    assert df['volume'].tolist() == [100_000]                 # EastMoney 单位是手


def test_etf_dividends_come_from_cumulative_totals(ak, monkeypatch, tmp_path):
    monkeypatch.setattr(akshare_dividend, '_CACHE_DIR', str(tmp_path))
    ak.fund_etf_dividend_sina = lambda symbol: pd.DataFrame(
        {'日期': ['2026-09-18', '2026-12-22', '2026-06-25'], '累计分红': [5.3905, 6.4989, 4.7701]})
    divs = akshare_dividend.fetch_dividends('511010.SH')
    assert [(str(d.ex_date), round(d.dps, 4)) for d in divs] == [
        ('2026-06-25', 4.7701), ('2026-09-18', 0.6204), ('2026-12-22', 1.1084)]


def test_etf_that_never_pays_returns_empty_and_caches_it(ak, monkeypatch, tmp_path):
    monkeypatch.setattr(akshare_dividend, '_CACHE_DIR', str(tmp_path))
    ak.fund_etf_dividend_sina = lambda symbol: pd.DataFrame({'日期': [], '累计分红': []})
    assert akshare_dividend.fetch_dividends('518880.SH') == []
    ak.fund_etf_dividend_sina = lambda symbol: pytest.fail('应当命中缓存')
    assert akshare_dividend.fetch_dividends('518880.SH') == []
