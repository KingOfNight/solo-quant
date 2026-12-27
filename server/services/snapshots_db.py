"""实盘净值快照数据层（server 自有，存于应用库 server/app.db）。

account_snapshots / position_snapshots 是不可再生的账户记录，放 app.db，
与"可丢可重拉"的行情库 quant.db 隔离。仿 auth_db / walkforward_db，同库共用。
"""
import datetime
import sqlite3
from typing import List, Optional

from server.services.auth_db import APP_DB_PATH


def get_conn():
    conn = sqlite3.connect(APP_DB_PATH, timeout=10)
    conn.execute('PRAGMA journal_mode=WAL')
    conn.execute('PRAGMA busy_timeout=5000')
    return conn


def init_snapshot_tables():
    """创建 account_snapshots / position_snapshots。幂等。"""
    with get_conn() as conn:
        conn.execute('''
            CREATE TABLE IF NOT EXISTS account_snapshots (
                ts                   TEXT NOT NULL,
                account_id           TEXT NOT NULL,
                net_liquidation      REAL,
                total_cash           REAL,
                gross_position_value REAL,
                unrealized_pnl       REAL,
                realized_pnl         REAL,
                PRIMARY KEY (ts, account_id)
            )
        ''')
        conn.execute('''
            CREATE TABLE IF NOT EXISTS position_snapshots (
                ts             TEXT NOT NULL,
                account_id     TEXT NOT NULL,
                symbol         TEXT NOT NULL,
                qty            REAL,
                avg_cost       REAL,
                market_value   REAL,
                unrealized_pnl REAL,
                PRIMARY KEY (ts, account_id, symbol)
            )
        ''')
        conn.execute('CREATE INDEX IF NOT EXISTS idx_acct_snap_ts ON account_snapshots(account_id, ts)')
        conn.commit()


def insert_snapshot(account: dict, positions: List[dict], ts: Optional[str] = None) -> str:
    """写一份账户快照 + 逐标的持仓快照，同一时间戳。返回该 ts。"""
    ts = ts or datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    acct_id = account.get('id') or 'unknown'
    with get_conn() as conn:
        conn.execute(
            'INSERT OR REPLACE INTO account_snapshots '
            '(ts, account_id, net_liquidation, total_cash, gross_position_value, unrealized_pnl, realized_pnl) '
            'VALUES (?, ?, ?, ?, ?, ?, ?)',
            (ts, acct_id, account.get('net_liquidation'), account.get('total_cash'),
             account.get('gross_position_value'), account.get('unrealized_pnl'), account.get('realized_pnl')),
        )
        for p in positions:
            conn.execute(
                'INSERT OR REPLACE INTO position_snapshots '
                '(ts, account_id, symbol, qty, avg_cost, market_value, unrealized_pnl) '
                'VALUES (?, ?, ?, ?, ?, ?, ?)',
                (ts, acct_id, p.get('symbol'), p.get('qty'), p.get('avg_cost'),
                 p.get('market_value'), p.get('unrealized_pnl')),
            )
        conn.commit()
    return ts


def peak_net_liquidation(account_id: str) -> Optional[float]:
    """历史净值峰值，用于回撤计算。"""
    with get_conn() as conn:
        row = conn.execute(
            'SELECT MAX(net_liquidation) FROM account_snapshots WHERE account_id = ?',
            (account_id,),
        ).fetchone()
    return row[0] if row and row[0] is not None else None


def query_account_history(days: int = 90, account_id: Optional[str] = None) -> List[dict]:
    """返回最近 days 天的账户快照（升序）。account_id 为空时取记录最多的账户。"""
    since = (datetime.datetime.now() - datetime.timedelta(days=days)).strftime('%Y-%m-%d %H:%M:%S')
    with get_conn() as conn:
        if not account_id:
            row = conn.execute(
                'SELECT account_id FROM account_snapshots GROUP BY account_id '
                'ORDER BY COUNT(*) DESC LIMIT 1'
            ).fetchone()
            if not row:
                return []
            account_id = row[0]
        rows = conn.execute(
            'SELECT ts, net_liquidation, total_cash, gross_position_value, unrealized_pnl, realized_pnl '
            'FROM account_snapshots WHERE account_id = ? AND ts >= ? ORDER BY ts',
            (account_id, since),
        ).fetchall()
    return [dict(ts=r[0], net_liquidation=r[1], total_cash=r[2], gross_position_value=r[3],
                unrealized_pnl=r[4], realized_pnl=r[5]) for r in rows]
