import os
import sqlite3
from typing import List, Optional

import pandas as pd

from crawler.common.logger import get_logger

logger = get_logger(__name__)

DB_PATH = os.path.join(os.path.dirname(__file__), 'quant.db')


def get_conn():
    """获取 SQLite 连接。

    启用 WAL（读写并发、显著降低锁冲突）+ busy_timeout（偶发锁自动重试而非
    立即抛 `database is locked`）。调度器、server、实盘采集多方并发写同一库时需要。
    """
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.execute('PRAGMA journal_mode=WAL')
    conn.execute('PRAGMA busy_timeout=5000')
    return conn


def init_db():
    """初始化数据库，建立 stock_prices 表（支持多粒度：1d / 5m / 1m 等）"""
    with get_conn() as conn:
        conn.execute('''
            CREATE TABLE IF NOT EXISTS stock_prices (
                ticker      TEXT    NOT NULL,
                datetime    TEXT    NOT NULL,
                interval    TEXT    NOT NULL DEFAULT '1d',
                open        REAL,
                high        REAL,
                low         REAL,
                close       REAL,
                adj_close   REAL,
                volume      INTEGER,
                buy_volume  INTEGER,
                sell_volume INTEGER,
                PRIMARY KEY (ticker, datetime, interval)
            )
        ''')
        conn.execute(
            'CREATE INDEX IF NOT EXISTS idx_ticker_dt_interval '
            'ON stock_prices (ticker, datetime, interval)'
        )
        conn.commit()

        # 兼容迁移：为已有表添加新列
        for col in ['buy_volume INTEGER', 'sell_volume INTEGER']:
            try:
                conn.execute(f'ALTER TABLE stock_prices ADD COLUMN {col}')
                conn.commit()
            except sqlite3.OperationalError:
                pass  # 列已存在

    logger.info('数据库初始化完成：%s', DB_PATH)


def init_indices_tables():
    """初始化波动率指数与情绪指标独立表。

    - market_indices: VIX / VVIX / SKEW 等带 OHLC 的指数（无 volume、无 adj_close）
    - market_sentiment: CNN Fear & Greed 等标量指标（value + 可选 category）
    """
    with get_conn() as conn:
        conn.execute('''
            CREATE TABLE IF NOT EXISTS market_indices (
                datetime TEXT NOT NULL,
                symbol   TEXT NOT NULL,
                open     REAL,
                high     REAL,
                low      REAL,
                close    REAL,
                PRIMARY KEY (datetime, symbol)
            )
        ''')
        conn.execute(
            'CREATE INDEX IF NOT EXISTS idx_market_indices_symbol_dt '
            'ON market_indices (symbol, datetime)'
        )

        conn.execute('''
            CREATE TABLE IF NOT EXISTS market_sentiment (
                datetime  TEXT NOT NULL,
                indicator TEXT NOT NULL,
                value     REAL,
                category  TEXT,
                PRIMARY KEY (datetime, indicator)
            )
        ''')
        conn.execute(
            'CREATE INDEX IF NOT EXISTS idx_market_sentiment_ind_dt '
            'ON market_sentiment (indicator, datetime)'
        )
        conn.commit()

    logger.info('指数/情绪表初始化完成：market_indices, market_sentiment')


def init_news_table():
    """初始化新闻表 news_articles（含 VADER 情绪打分）。

    - article_id: 数据源原始 ID（如 Alpaca 的 id），UNIQUE
    - symbols: JSON 数组字符串，如 '["AAPL","MSFT"]'
    - sentiment_compound: VADER 复合分（-1 ~ 1）
    """
    with get_conn() as conn:
        conn.execute('''
            CREATE TABLE IF NOT EXISTS news_articles (
                id                  INTEGER PRIMARY KEY AUTOINCREMENT,
                article_id          TEXT UNIQUE NOT NULL,
                created_at          TEXT NOT NULL,
                source              TEXT NOT NULL,
                headline            TEXT,
                summary             TEXT,
                url                 TEXT,
                symbols             TEXT,
                sentiment_compound  REAL,
                sentiment_pos       REAL,
                sentiment_neg       REAL,
                sentiment_neu       REAL
            )
        ''')
        conn.execute(
            'CREATE INDEX IF NOT EXISTS idx_news_created '
            'ON news_articles (created_at)'
        )
        conn.execute(
            'CREATE INDEX IF NOT EXISTS idx_news_source_created '
            'ON news_articles (source, created_at)'
        )
        conn.commit()
    logger.info('新闻表初始化完成：news_articles')


def insert_news(records: list) -> int:
    """批量写入新闻。records 为 dict 列表，需含：
    article_id, created_at, source, headline, summary, url, symbols(JSON str),
    sentiment_compound, sentiment_pos, sentiment_neg, sentiment_neu。
    重复 article_id 自动忽略（INSERT OR IGNORE）。
    """
    if not records:
        return 0
    with get_conn() as conn:
        cur = conn.executemany(
            'INSERT OR IGNORE INTO news_articles '
            '(article_id, created_at, source, headline, summary, url, symbols, '
            ' sentiment_compound, sentiment_pos, sentiment_neg, sentiment_neu) '
            'VALUES (:article_id, :created_at, :source, :headline, :summary, '
            ' :url, :symbols, :sentiment_compound, :sentiment_pos, '
            ' :sentiment_neg, :sentiment_neu)',
            records
        )
        conn.commit()
        return cur.rowcount


def get_latest_news_time(source: str) -> Optional[str]:
    """返回某来源最新新闻时间，用于增量拉取"""
    with get_conn() as conn:
        row = conn.execute(
            'SELECT MAX(created_at) FROM news_articles WHERE source = ?',
            (source,)
        ).fetchone()
    return row[0] if row and row[0] else None


def query_news(symbol: Optional[str] = None, start: Optional[str] = None,
                end: Optional[str] = None, limit: int = 1000) -> pd.DataFrame:
    """查询新闻。symbol 用 LIKE 在 symbols JSON 串中匹配。"""
    sql = ('SELECT created_at, source, headline, summary, url, symbols, '
           'sentiment_compound, sentiment_pos, sentiment_neg, sentiment_neu '
           'FROM news_articles WHERE 1=1')
    params = []
    if symbol:
        sql += ' AND symbols LIKE ?'
        params.append(f'%"{symbol}"%')
    if start:
        sql += ' AND created_at >= ?'
        params.append(start)
    if end:
        sql += ' AND created_at <= ?'
        params.append(end)
    sql += ' ORDER BY created_at LIMIT ?'
    params.append(limit)
    with get_conn() as conn:
        df = pd.read_sql_query(sql, conn, params=params,
                                index_col='created_at',
                                parse_dates=['created_at'])
    return df


def insert_market_indices(symbol: str, df: pd.DataFrame) -> int:
    """批量写入指数 OHLC。index 为 datetime 字符串，列含 open/high/low/close。

    重复 (datetime, symbol) 自动覆盖（REPLACE）。
    """
    if df is None or df.empty:
        return 0

    df = df.copy()
    df.index.name = 'datetime'
    df.index = df.index.astype(str)
    df = df.rename(columns={
        'Open': 'open', 'High': 'high', 'Low': 'low', 'Close': 'close',
    })
    df['symbol'] = symbol

    cols = ['datetime', 'symbol', 'open', 'high', 'low', 'close']
    records = df.reset_index()[cols].to_dict('records')

    with get_conn() as conn:
        conn.executemany(
            'INSERT OR REPLACE INTO market_indices '
            '(datetime, symbol, open, high, low, close) '
            'VALUES (:datetime, :symbol, :open, :high, :low, :close)',
            records
        )
        conn.commit()
    return len(records)


def get_latest_market_index(symbol: str) -> Optional[str]:
    """返回某指数在 market_indices 中的最新 datetime 字符串，用于增量更新"""
    with get_conn() as conn:
        row = conn.execute(
            'SELECT MAX(datetime) FROM market_indices WHERE symbol = ?',
            (symbol,)
        ).fetchone()
    return row[0] if row and row[0] else None


def query_market_indices(symbol: str, start: str = None, end: str = None) -> pd.DataFrame:
    sql = 'SELECT datetime, open, high, low, close FROM market_indices WHERE symbol = ?'
    params = [symbol]
    if start:
        sql += ' AND datetime >= ?'
        params.append(start)
    if end:
        sql += ' AND datetime <= ?'
        params.append(end)
    sql += ' ORDER BY datetime'
    with get_conn() as conn:
        df = pd.read_sql_query(sql, conn, params=params,
                               index_col='datetime', parse_dates=['datetime'])
    return df


def insert_market_sentiment(indicator: str, df: pd.DataFrame) -> int:
    """批量写入情绪指标。index 为 datetime 字符串，列含 value、可选 category。

    重复 (datetime, indicator) 自动覆盖。
    """
    if df is None or df.empty:
        return 0

    df = df.copy()
    df.index.name = 'datetime'
    df.index = df.index.astype(str)
    if 'category' not in df.columns:
        df['category'] = None
    df['indicator'] = indicator

    cols = ['datetime', 'indicator', 'value', 'category']
    records = df.reset_index()[cols].to_dict('records')

    with get_conn() as conn:
        conn.executemany(
            'INSERT OR REPLACE INTO market_sentiment '
            '(datetime, indicator, value, category) '
            'VALUES (:datetime, :indicator, :value, :category)',
            records
        )
        conn.commit()
    return len(records)


def get_latest_sentiment(indicator: str) -> Optional[str]:
    with get_conn() as conn:
        row = conn.execute(
            'SELECT MAX(datetime) FROM market_sentiment WHERE indicator = ?',
            (indicator,)
        ).fetchone()
    return row[0] if row and row[0] else None


def query_market_sentiment(indicator: str, start: str = None, end: str = None) -> pd.DataFrame:
    sql = 'SELECT datetime, value, category FROM market_sentiment WHERE indicator = ?'
    params = [indicator]
    if start:
        sql += ' AND datetime >= ?'
        params.append(start)
    if end:
        sql += ' AND datetime <= ?'
        params.append(end)
    sql += ' ORDER BY datetime'
    with get_conn() as conn:
        df = pd.read_sql_query(sql, conn, params=params,
                               index_col='datetime', parse_dates=['datetime'])
    return df


def insert_ohlcv(ticker: str, df: pd.DataFrame, interval: str = '1d') -> int:
    """批量写入 OHLCV 数据，重复 (ticker, datetime, interval) 自动覆盖（REPLACE）"""
    if df is None or df.empty:
        return 0

    df = df.copy()
    df.index.name = 'datetime'
    df.index = df.index.astype(str)

    # 兼容旧版调用：列名大写时转小写
    df = df.rename(columns={
        'Open': 'open', 'High': 'high', 'Low': 'low',
        'Close': 'close', 'Adj Close': 'adj_close', 'Volume': 'volume'
    })

    df['ticker'] = ticker
    df['interval'] = interval

    cols = ['ticker', 'datetime', 'interval', 'open', 'high', 'low', 'close', 'adj_close', 'volume',
            'buy_volume', 'sell_volume']
    existing = [c for c in cols if c in df.reset_index().columns]
    records = df.reset_index()[existing].to_dict('records')

    with get_conn() as conn:
        conn.executemany(
            f'INSERT OR REPLACE INTO stock_prices ({",".join(existing)}) '
            f'VALUES ({",".join(":" + c for c in existing)})',
            records
        )
        conn.commit()

    return len(records)


def query_prices(ticker: str, start: str = None, end: str = None,
                 interval: str = '1d') -> pd.DataFrame:
    """查询价格数据，返回 DataFrame（index 为 datetime）"""
    sql = ('SELECT datetime, open, high, low, close, adj_close, volume, buy_volume, sell_volume '
           'FROM stock_prices WHERE ticker = ? AND interval = ?')
    params = [ticker, interval]
    if start:
        sql += ' AND datetime >= ?'
        params.append(start)
    if end:
        sql += ' AND datetime <= ?'
        params.append(end)
    sql += ' ORDER BY datetime'

    with get_conn() as conn:
        df = pd.read_sql_query(sql, conn, params=params,
                               index_col='datetime', parse_dates=['datetime'])
    return df


def get_latest_date(ticker: str, interval: str = '1d') -> Optional[str]:
    """获取某标的在指定粒度下数据库中的最新时间戳，用于增量更新"""
    with get_conn() as conn:
        row = conn.execute(
            'SELECT MAX(datetime) FROM stock_prices WHERE ticker = ? AND interval = ?',
            (ticker, interval)
        ).fetchone()
    return row[0] if row and row[0] else None


def get_all_tickers() -> List[str]:
    """返回数据库中所有标的代码"""
    with get_conn() as conn:
        rows = conn.execute(
            'SELECT DISTINCT ticker FROM stock_prices ORDER BY ticker'
        ).fetchall()
    return [r[0] for r in rows]


def init_strategy_tables():
    """创建策略管理相关表：strategy_definitions, strategy_configs, backtest_jobs"""
    with get_conn() as conn:
        conn.execute('''
            CREATE TABLE IF NOT EXISTS strategy_definitions (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                strategy_id   TEXT NOT NULL,
                name          TEXT NOT NULL,
                version       INTEGER NOT NULL,
                script_path   TEXT NOT NULL,
                params_schema TEXT NOT NULL,
                changelog     TEXT DEFAULT '',
                status        TEXT DEFAULT 'active',
                created_at    TEXT DEFAULT (datetime('now')),
                UNIQUE(strategy_id, version)
            )
        ''')
        conn.execute('''
            CREATE TABLE IF NOT EXISTS strategy_configs (
                id               INTEGER PRIMARY KEY AUTOINCREMENT,
                strategy_id      TEXT NOT NULL,
                strategy_version INTEGER NOT NULL,
                config_name      TEXT NOT NULL,
                config_version   INTEGER NOT NULL,
                params           TEXT NOT NULL,
                note             TEXT DEFAULT '',
                created_at       TEXT DEFAULT (datetime('now')),
                UNIQUE(strategy_id, config_name, config_version)
            )
        ''')
        conn.execute('''
            CREATE TABLE IF NOT EXISTS backtest_jobs (
                id               INTEGER PRIMARY KEY AUTOINCREMENT,
                strategy_id      TEXT NOT NULL,
                strategy_version INTEGER NOT NULL,
                config_name      TEXT,
                config_version   INTEGER,
                params_snapshot  TEXT NOT NULL,
                ticker           TEXT NOT NULL,
                fromdate         TEXT NOT NULL,
                todate           TEXT NOT NULL,
                cash             REAL NOT NULL,
                commission       REAL NOT NULL,
                status           TEXT DEFAULT 'running',
                metrics          TEXT,
                raw_output       TEXT,
                error            TEXT,
                equity_curve     TEXT,
                created_at       TEXT DEFAULT (datetime('now')),
                completed_at     TEXT
            )
        ''')
        conn.commit()

        # 兼容迁移：为已有 backtest_jobs 表添加新列
        for col in ['equity_curve TEXT', 'trades TEXT']:
            try:
                conn.execute(f'ALTER TABLE backtest_jobs ADD COLUMN {col}')
                conn.commit()
            except sqlite3.OperationalError:
                pass  # 列已存在

    logger.info('策略管理表初始化完成')


if __name__ == '__main__':
    init_db()
    init_indices_tables()
    init_strategy_tables()
