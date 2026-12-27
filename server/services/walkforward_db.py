"""Walk-forward 任务数据层（server 自有，存于应用库 server/app.db）。

与行情库 quant.db 隔离：WF 结果是不可再生的研究产物，与"可丢可重拉"的行情不同。
表结构与 DAO 仿 auth_db.py；同库共用 app.db。
"""
import json
import sqlite3
from typing import List, Optional

from server.services.auth_db import APP_DB_PATH


def get_conn():
    conn = sqlite3.connect(APP_DB_PATH, timeout=10)
    conn.execute('PRAGMA journal_mode=WAL')
    conn.execute('PRAGMA busy_timeout=5000')
    return conn


def init_walkforward_table():
    """创建 walkforward_jobs 表。幂等。"""
    with get_conn() as conn:
        conn.execute('''
            CREATE TABLE IF NOT EXISTS walkforward_jobs (
                id           INTEGER PRIMARY KEY AUTOINCREMENT,
                strategy_id  TEXT NOT NULL,
                ticker       TEXT NOT NULL,
                grid         TEXT NOT NULL,
                cash         REAL NOT NULL,
                commission   REAL NOT NULL,
                status       TEXT DEFAULT 'running',
                verdict      TEXT,
                summary      TEXT,
                splits       TEXT,
                error        TEXT,
                created_at   TEXT DEFAULT (datetime('now')),
                completed_at TEXT
            )
        ''')
        conn.execute('CREATE INDEX IF NOT EXISTS idx_wf_strategy ON walkforward_jobs(strategy_id)')
        conn.commit()


def create_job(strategy_id: str, ticker: str, grid: dict, cash: float, commission: float) -> int:
    with get_conn() as conn:
        cur = conn.execute(
            'INSERT INTO walkforward_jobs (strategy_id, ticker, grid, cash, commission, status) '
            "VALUES (?, ?, ?, ?, ?, 'running')",
            (strategy_id, ticker, json.dumps(grid), cash, commission),
        )
        conn.commit()
        return cur.lastrowid


def complete_job(job_id: int, verdict: str, summary: dict, splits: list, grid: dict) -> None:
    with get_conn() as conn:
        conn.execute(
            "UPDATE walkforward_jobs SET status='completed', verdict=?, summary=?, splits=?, "
            "grid=?, completed_at=datetime('now') WHERE id=?",
            (verdict, json.dumps(summary, ensure_ascii=False), json.dumps(splits, ensure_ascii=False),
             json.dumps(grid), job_id),
        )
        conn.commit()


def fail_job(job_id: int, error: str) -> None:
    with get_conn() as conn:
        conn.execute(
            "UPDATE walkforward_jobs SET status='failed', error=?, completed_at=datetime('now') WHERE id=?",
            (error, job_id),
        )
        conn.commit()


def _row_to_dict(row) -> dict:
    return dict(
        id=row[0], strategy_id=row[1], ticker=row[2],
        grid=json.loads(row[3]) if row[3] else None,
        cash=row[4], commission=row[5], status=row[6], verdict=row[7],
        summary=json.loads(row[8]) if row[8] else None,
        splits=json.loads(row[9]) if row[9] else None,
        error=row[10], created_at=row[11], completed_at=row[12],
    )


_COLS = ('id, strategy_id, ticker, grid, cash, commission, status, verdict, '
         'summary, splits, error, created_at, completed_at')


def get_job(job_id: int) -> Optional[dict]:
    with get_conn() as conn:
        row = conn.execute(f'SELECT {_COLS} FROM walkforward_jobs WHERE id=?', (job_id,)).fetchone()
    return _row_to_dict(row) if row else None


def list_jobs(strategy_id: Optional[str] = None, limit: int = 100) -> List[dict]:
    sql = f'SELECT {_COLS} FROM walkforward_jobs'
    params: list = []
    if strategy_id:
        sql += ' WHERE strategy_id=?'
        params.append(strategy_id)
    sql += ' ORDER BY id DESC LIMIT ?'
    params.append(limit)
    with get_conn() as conn:
        rows = conn.execute(sql, params).fetchall()
    return [_row_to_dict(r) for r in rows]
