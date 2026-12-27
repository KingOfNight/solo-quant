"""策略管理数据层：策略定义、参数配置、回测记录 CRUD。"""

import json
from datetime import datetime
from typing import Any, Dict, List, Optional

from crawler.db.database import get_conn


# ── 策略定义 ──────────────────────────────────────────────────

def upsert_strategy(strategy_id: str, name: str, script_path: str,
                    params_schema: list, changelog: str = '') -> dict:
    """扫描结果入库：新策略创建 v1，Schema 变化则创建新版本。"""
    with get_conn() as conn:
        row = conn.execute(
            'SELECT version, params_schema FROM strategy_definitions '
            'WHERE strategy_id = ? AND status = "active" ORDER BY version DESC LIMIT 1',
            (strategy_id,)
        ).fetchone()

        schema_json = json.dumps(params_schema, ensure_ascii=False, sort_keys=True)

        if row is None:
            version = 1
        else:
            existing_schema = row[1]
            if json.dumps(json.loads(existing_schema), ensure_ascii=False, sort_keys=True) == schema_json:
                return {'strategy_id': strategy_id, 'version': row[0], 'action': 'unchanged'}
            version = row[0] + 1

        # 创建新版本前，把该策略现存 active 版本全部降级为 deprecated：保证同时只有一个
        # active 版本（最新），旧版本作为历史保留可查。否则每次 schema 变更都会多留一个
        # active 版本，前端版本选择器会堆积多个"active"、令人误解。
        conn.execute(
            'UPDATE strategy_definitions SET status = "deprecated" '
            'WHERE strategy_id = ? AND status = "active"',
            (strategy_id,)
        )
        conn.execute(
            'INSERT INTO strategy_definitions (strategy_id, name, version, script_path, params_schema, changelog) '
            'VALUES (?, ?, ?, ?, ?, ?)',
            (strategy_id, name, version, script_path, schema_json, changelog)
        )
        conn.commit()
        return {'strategy_id': strategy_id, 'version': version, 'action': 'created'}


def get_strategies() -> List[dict]:
    """获取所有策略（每个策略只返回最新 active 版本）。"""
    with get_conn() as conn:
        rows = conn.execute('''
            SELECT d.strategy_id, d.name, d.version, d.params_schema, d.status, d.created_at
            FROM strategy_definitions d
            INNER JOIN (
                SELECT strategy_id, MAX(version) as max_version
                FROM strategy_definitions WHERE status = 'active'
                GROUP BY strategy_id
            ) latest ON d.strategy_id = latest.strategy_id AND d.version = latest.max_version
            ORDER BY d.strategy_id
        ''').fetchall()

    return [
        {
            'strategy_id': r[0], 'name': r[1], 'version': r[2],
            'params_schema': json.loads(r[3]), 'status': r[4], 'created_at': r[5],
        }
        for r in rows
    ]


def get_strategy_detail(strategy_id: str) -> List[dict]:
    """获取策略所有版本。"""
    with get_conn() as conn:
        rows = conn.execute(
            'SELECT version, name, params_schema, changelog, status, created_at, script_path '
            'FROM strategy_definitions WHERE strategy_id = ? ORDER BY version DESC',
            (strategy_id,)
        ).fetchall()

    return [
        {
            'version': r[0], 'name': r[1], 'params_schema': json.loads(r[2]),
            'changelog': r[3], 'status': r[4], 'created_at': r[5], 'script_path': r[6],
        }
        for r in rows
    ]


def deprecate_strategy(strategy_id: str):
    """将策略所有 active 版本标记为 deprecated。"""
    with get_conn() as conn:
        conn.execute(
            'UPDATE strategy_definitions SET status = "deprecated" '
            'WHERE strategy_id = ? AND status = "active"',
            (strategy_id,)
        )
        conn.commit()


def get_strategy_version(strategy_id: str, version: int) -> Optional[dict]:
    """获取策略指定版本信息。"""
    with get_conn() as conn:
        row = conn.execute(
            'SELECT version, name, params_schema, script_path, status '
            'FROM strategy_definitions WHERE strategy_id = ? AND version = ?',
            (strategy_id, version)
        ).fetchone()

    if not row:
        return None
    return {
        'version': row[0], 'name': row[1], 'params_schema': json.loads(row[2]),
        'script_path': row[3], 'status': row[4],
    }


# ── 参数配置 ──────────────────────────────────────────────────

def validate_params(params: Dict[str, Any], params_schema: list) -> Optional[str]:
    """基于 schema 校验参数值，返回错误信息或 None。"""
    schema_map = {p['arg']: p for p in params_schema}
    for key, value in params.items():
        if key not in schema_map:
            return f'未知参数: {key}'
        p = schema_map[key]
        if p.get('min') is not None and value < p['min']:
            return f'参数 {p["label"]} 不能小于 {p["min"]}'
        if p.get('max') is not None and value > p['max']:
            return f'参数 {p["label"]} 不能大于 {p["max"]}'
    return None


def create_config(strategy_id: str, strategy_version: int, config_name: str,
                  params: dict, note: str = '') -> dict:
    """创建参数配置（版本自增）。"""
    with get_conn() as conn:
        row = conn.execute(
            'SELECT MAX(config_version) FROM strategy_configs '
            'WHERE strategy_id = ? AND config_name = ?',
            (strategy_id, config_name)
        ).fetchone()
        config_version = (row[0] or 0) + 1

        params_json = json.dumps(params, ensure_ascii=False)
        conn.execute(
            'INSERT INTO strategy_configs '
            '(strategy_id, strategy_version, config_name, config_version, params, note) '
            'VALUES (?, ?, ?, ?, ?, ?)',
            (strategy_id, strategy_version, config_name, config_version, params_json, note)
        )
        conn.commit()

    return {
        'strategy_id': strategy_id, 'strategy_version': strategy_version,
        'config_name': config_name, 'config_version': config_version,
        'params': params, 'note': note,
    }


def get_configs(strategy_id: str) -> List[dict]:
    """获取策略的所有配置（每个配置名只返回最新版本）。"""
    with get_conn() as conn:
        rows = conn.execute('''
            SELECT c.config_name, c.config_version, c.strategy_version, c.params, c.note, c.created_at
            FROM strategy_configs c
            INNER JOIN (
                SELECT strategy_id, config_name, MAX(config_version) as max_ver
                FROM strategy_configs WHERE strategy_id = ?
                GROUP BY strategy_id, config_name
            ) latest ON c.strategy_id = latest.strategy_id
                AND c.config_name = latest.config_name
                AND c.config_version = latest.max_ver
            ORDER BY c.created_at DESC
        ''', (strategy_id,)).fetchall()

    return [
        {
            'config_name': r[0], 'config_version': r[1], 'strategy_version': r[2],
            'params': json.loads(r[3]), 'note': r[4], 'created_at': r[5],
        }
        for r in rows
    ]


def get_config_history(strategy_id: str, config_name: str) -> List[dict]:
    """获取配置的所有版本。"""
    with get_conn() as conn:
        rows = conn.execute(
            'SELECT config_version, strategy_version, params, note, created_at '
            'FROM strategy_configs WHERE strategy_id = ? AND config_name = ? '
            'ORDER BY config_version DESC',
            (strategy_id, config_name)
        ).fetchall()

    return [
        {
            'config_name': config_name, 'config_version': r[0], 'strategy_version': r[1],
            'params': json.loads(r[2]), 'note': r[3], 'created_at': r[4],
        }
        for r in rows
    ]


# ── 回测记录 ──────────────────────────────────────────────────

def create_backtest_job(strategy_id: str, strategy_version: int, ticker: str,
                        fromdate: str, todate: str, cash: float, commission: float,
                        params_snapshot: dict, config_name: str = None,
                        config_version: int = None) -> int:
    """创建回测记录，返回 job id。"""
    with get_conn() as conn:
        cursor = conn.execute(
            'INSERT INTO backtest_jobs '
            '(strategy_id, strategy_version, config_name, config_version, params_snapshot, '
            'ticker, fromdate, todate, cash, commission) '
            'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
            (strategy_id, strategy_version, config_name, config_version,
             json.dumps(params_snapshot, ensure_ascii=False),
             ticker, fromdate, todate, cash, commission)
        )
        conn.commit()
        return cursor.lastrowid


def update_backtest_job(job_id: int, success: bool, metrics: dict = None,
                        raw_output: str = '', error: str = None,
                        equity_curve: list = None, trades: list = None):
    """更新回测结果。"""
    status = 'completed' if success else 'failed'
    equity_json = json.dumps(equity_curve, ensure_ascii=False) if equity_curve else None
    trades_json = json.dumps(trades, ensure_ascii=False) if trades else None
    with get_conn() as conn:
        conn.execute(
            'UPDATE backtest_jobs SET status = ?, metrics = ?, raw_output = ?, error = ?, '
            'equity_curve = ?, trades = ?, completed_at = datetime("now") WHERE id = ?',
            (status, json.dumps(metrics or {}, ensure_ascii=False), raw_output, error,
             equity_json, trades_json, job_id)
        )
        conn.commit()


def get_backtest_history(strategy_id: str = None, ticker: str = None,
                         limit: int = 50) -> List[dict]:
    """查询回测历史。"""
    sql = 'SELECT id, strategy_id, strategy_version, config_name, config_version, ticker, ' \
          'fromdate, todate, cash, commission, status, metrics, error, created_at ' \
          'FROM backtest_jobs WHERE 1=1'
    params = []
    if strategy_id:
        sql += ' AND strategy_id = ?'
        params.append(strategy_id)
    if ticker:
        sql += ' AND ticker = ?'
        params.append(ticker)
    sql += ' ORDER BY created_at DESC LIMIT ?'
    params.append(limit)

    with get_conn() as conn:
        rows = conn.execute(sql, params).fetchall()

    return [
        {
            'id': r[0], 'strategy_id': r[1], 'strategy_version': r[2],
            'config_name': r[3], 'config_version': r[4], 'ticker': r[5],
            'fromdate': r[6], 'todate': r[7], 'cash': r[8], 'commission': r[9],
            'status': r[10], 'metrics': json.loads(r[11]) if r[11] else {},
            'error': r[12], 'created_at': r[13],
        }
        for r in rows
    ]


def get_backtest_detail(job_id: int) -> Optional[dict]:
    """获取单条回测详情。"""
    with get_conn() as conn:
        row = conn.execute(
            'SELECT id, strategy_id, strategy_version, config_name, config_version, '
            'params_snapshot, ticker, fromdate, todate, cash, commission, '
            'status, metrics, raw_output, error, created_at, completed_at, equity_curve, trades '
            'FROM backtest_jobs WHERE id = ?',
            (job_id,)
        ).fetchone()

    if not row:
        return None
    return {
        'id': row[0], 'strategy_id': row[1], 'strategy_version': row[2],
        'config_name': row[3], 'config_version': row[4],
        'params_snapshot': json.loads(row[5]), 'ticker': row[6],
        'fromdate': row[7], 'todate': row[8], 'cash': row[9], 'commission': row[10],
        'status': row[11], 'metrics': json.loads(row[12]) if row[12] else {},
        'raw_output': row[13] or '', 'error': row[14],
        'created_at': row[15], 'completed_at': row[16],
        'equity_curve': json.loads(row[17]) if row[17] else [],
        'trades': json.loads(row[18]) if row[18] else [],
    }


def get_backtest_equity(job_id: int) -> Optional[list]:
    """获取回测的逐日净值数据。返回 JSON 数组或 None（记录不存在）。"""
    with get_conn() as conn:
        row = conn.execute(
            'SELECT equity_curve FROM backtest_jobs WHERE id = ?',
            (job_id,)
        ).fetchone()

    if row is None:
        return None
    return json.loads(row[0]) if row[0] else []


def delete_backtest_job(job_id: int) -> bool:
    """删除单条回测记录，返回是否成功。"""
    with get_conn() as conn:
        cursor = conn.execute('DELETE FROM backtest_jobs WHERE id = ?', (job_id,))
        conn.commit()
        return cursor.rowcount > 0


def delete_backtest_jobs(ids: List[int]) -> int:
    """批量删除回测记录，返回实际删除数量。"""
    if not ids:
        return 0
    placeholders = ','.join('?' for _ in ids)
    with get_conn() as conn:
        cursor = conn.execute(f'DELETE FROM backtest_jobs WHERE id IN ({placeholders})', ids)
        conn.commit()
        return cursor.rowcount


def get_backtest_compare(ids: List[int]) -> List[dict]:
    """获取多条回测记录用于对比。"""
    if not ids:
        return []
    placeholders = ','.join('?' for _ in ids)
    with get_conn() as conn:
        rows = conn.execute(
            f'SELECT id, strategy_id, strategy_version, config_name, '
            f'params_snapshot, ticker, metrics, status '
            f'FROM backtest_jobs WHERE id IN ({placeholders})',
            ids
        ).fetchall()

    return [
        {
            'id': r[0], 'strategy_id': r[1], 'strategy_version': r[2],
            'config_name': r[3], 'params_snapshot': json.loads(r[4]),
            'ticker': r[5], 'metrics': json.loads(r[6]) if r[6] else {},
            'status': r[7],
        }
        for r in rows
    ]
