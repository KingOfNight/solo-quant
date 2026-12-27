"""策略启用状态与自动下单流水（持久化层）。

**为什么放在 crawler/db**：写入的是 Web（server 进程），读取并据此下单的是
scheduler（crawler 进程）。既有依赖方向是 server → crawler，反过来会让爬虫依赖
用户管理模块。与 crawler/db/settings.py 同一处理。

两张表分工：
  strategy_activations —— 「哪个策略在哪个标的上启用了、手动还是自动、风控多少」
  auto_orders          —— 每一次自动下单的流水。它不只是审计：**每日笔数上限
                          就是靠它统计的**，没有这张表那道闸门无从判断。
"""
import json
from datetime import date
from typing import Any, Dict, List, Optional

from crawler.common.logger import get_logger
from crawler.db.database import get_conn

logger = get_logger(__name__)

MODE_MANUAL = 'manual'
MODE_AUTO = 'auto'
STATUS_ACTIVE = 'active'
STATUS_PAUSED = 'paused'

#: 自动下单允许的 walkforward 判定。**只认 PASS**——WARN 表示部分窗口不稳，
#: 那种策略可以手动提醒、由人判断，但不该无人值守地拿真金白银去跑。
AUTO_ALLOWED_VERDICTS = ('PASS',)


class ActivationLocked(ValueError):
    """试图修改一条**正在运行**的配置。

    改动必须先暂停，理由有二：
      1. 17:00 的执行与编辑是竞态，改到一半被撞上没人能说清跑的是哪一版；
      2. 资金、重放起点、参数任何一项变动都可能让信号反向（实测起始 2 万 →
         无信号、10 万 → SELL 330 股）。运行中静默换配置，等于你以为在跑 A、
         实际在跑 B。

    继承 ValueError 以兼容既有 `except ValueError` 的调用方；路由层单独识别
    它并返回 409，好让前端能区分"填错了"和"得先暂停"。
    """


def init_activation_tables() -> None:
    """建表（幂等）。各入口自行调用。"""
    with get_conn() as conn:
        conn.execute('''
            CREATE TABLE IF NOT EXISTS strategy_activations (
                id               INTEGER PRIMARY KEY AUTOINCREMENT,
                strategy_id      TEXT    NOT NULL,
                strategy_version INTEGER,
                ticker           TEXT    NOT NULL,
                config_name      TEXT,
                config_version   INTEGER,
                params           TEXT    NOT NULL,
                mode             TEXT    NOT NULL,
                status           TEXT    NOT NULL DEFAULT 'active',
                -- 启用依据：**存快照而非只存 id**。walkforward 作业可能被重跑或
                -- 删除，届时"当初凭什么启用的"就查无对证了。
                wf_job_id        INTEGER,
                wf_verdict       TEXT,
                backtest_id      INTEGER,
                -- 风控参数（仅 auto 模式有意义）
                ib_account       TEXT    NOT NULL DEFAULT 'paper',
                max_order_value  REAL,
                max_orders_per_day INTEGER,
                -- 逗号分隔的标的白名单；留空表示只允许本 activation 自己的 ticker
                whitelist        TEXT,
                -- 你在该标的上的**实际**持股数与可投入现金。信号是把策略从历史起点
                -- 重放出来的，起始资金不同会走出完全不同的交易史（实测招行深跌网格：
                -- 起始 2 万时买不起前几档 → 今日无信号，10 万时则给出 SELL 330 股）。
                -- 不填等于按一个虚构的 10 万账户推荐，与你无关。
                holding_shares   INTEGER NOT NULL DEFAULT 0,
                available_cash   REAL    NOT NULL DEFAULT 0,
                -- 从哪天开始重放策略。**同样会改变信号**：实测招行深跌网格 2024-09-26，
                -- 从 2024-01-01 起重放给出 SELL 330 股，从 2006 年起重放则无信号。
                -- 应填你实际开始执行该策略的日期（通常＝你验证时用的回测起点）。
                replay_start     TEXT,
                created_at       TEXT    NOT NULL DEFAULT (datetime('now')),
                updated_at       TEXT    NOT NULL DEFAULT (datetime('now')),
                UNIQUE (strategy_id, ticker)
            )
        ''')
        conn.execute('''
            CREATE TABLE IF NOT EXISTS auto_orders (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                activation_id INTEGER NOT NULL,
                trade_date    TEXT    NOT NULL,
                ticker        TEXT    NOT NULL,
                action        TEXT    NOT NULL,
                qty           INTEGER NOT NULL,
                limit_price   REAL,
                ib_account    TEXT,
                ib_order_id   INTEGER,
                -- placed=已提交 / rejected=被风控拦下 / error=下单异常
                status        TEXT    NOT NULL,
                reason        TEXT,
                created_at    TEXT    NOT NULL DEFAULT (datetime('now'))
            )
        ''')
        # 每日笔数上限要按 (activation, 日期) 高频统计，没索引会随流水增长而变慢
        conn.execute('CREATE INDEX IF NOT EXISTS idx_auto_orders_day '
                     'ON auto_orders (activation_id, trade_date)')
        conn.commit()


def _param_error(strategy_id: str, params: Optional[dict]) -> Optional[str]:
    """参数是否被策略接受。不合法返回错误信息，合法或无从判断返回 None。

    校验放在**存储层**而非 API 层，与 auto 模式那几道门禁同理：任何调用方都绕不过。
    错参数写进去后要到执行时才炸，而那条路径过去会退化成「今日无下单意图」——
    表现为连续数周风平浪静，比报错危险得多。

    em-backtrader 不在包路径上，跟 ib_connect/executor 一样显式挂载。挂不上时
    只记警告并放行：那属于环境问题（没装 backtrader 的纯 API 部署），拿它挡住
    写入等于把一个无关故障伪装成参数错误。真正的兜底在执行器。
    """
    if not params:
        return None
    import os
    import sys
    embt = os.path.join(os.path.dirname(os.path.dirname(
        os.path.dirname(os.path.abspath(__file__)))), 'em-backtrader')
    if embt not in sys.path:
        sys.path.insert(0, embt)
    try:
        from strategy_loader import validate_params_for
    except Exception as e:
        logger.warning('参数校验不可用（%s），本次写入未校验 params', e)
        return None
    return validate_params_for(strategy_id, params)


def _row_to_dict(row, cols) -> Dict[str, Any]:
    d = dict(zip(cols, row))
    if d.get('params'):
        try:
            d['params'] = json.loads(d['params'])
        except json.JSONDecodeError:
            d['params'] = {}
    return d


_COLS = ('id', 'strategy_id', 'strategy_version', 'ticker', 'config_name',
         'config_version', 'params', 'mode', 'status', 'wf_job_id', 'wf_verdict',
         'backtest_id', 'ib_account', 'max_order_value', 'max_orders_per_day',
         'whitelist', 'holding_shares', 'available_cash', 'replay_start',
         'created_at', 'updated_at')


def upsert_activation(strategy_id: str, ticker: str, mode: str, params: dict,
                      strategy_version: Optional[int] = None,
                      config_name: Optional[str] = None,
                      config_version: Optional[int] = None,
                      wf_job_id: Optional[int] = None,
                      wf_verdict: Optional[str] = None,
                      backtest_id: Optional[int] = None,
                      ib_account: str = 'paper',
                      max_order_value: Optional[float] = None,
                      max_orders_per_day: Optional[int] = None,
                      whitelist: Optional[str] = None,
                      holding_shares: int = 0,
                      available_cash: float = 0.0,
                      replay_start: Optional[str] = None,
                      status: Optional[str] = None) -> Dict[str, Any]:
    """启用（或更新）一个策略-标的组合。

    auto 模式的门槛在这里**强制**，而不是只在 API 层劝阻：任何调用方都绕不过。
    风控参数在 auto 模式下必填——留空等于没有上限，那比不开自动更危险。

    status=None 表示「新建用 active、更新则保留原状态」。**不能无脑写 active**：
    编辑一条已暂停的配置时那等于保存即自动恢复运行，而「先暂停再改」正是为了
    避免改到一半被 17:00 的执行撞上。
    """
    if mode not in (MODE_MANUAL, MODE_AUTO):
        raise ValueError(f'mode 只能是 {MODE_MANUAL} 或 {MODE_AUTO}，收到 {mode!r}')
    if status is not None and status not in (STATUS_ACTIVE, STATUS_PAUSED):
        raise ValueError(f'未知状态 {status!r}')
    err = _param_error(strategy_id, params)
    if err:
        raise ValueError(f'参数不合法：{err}')

    init_activation_tables()
    # 运行中的配置不许改。放存储层而非路由层：任何调用方都绕不过，包括将来
    # 新增的入口。显式传 status 也不豁免——那只会变成一条绕过路径。
    existing = get_activation(strategy_id, ticker)
    if existing and existing['status'] == STATUS_ACTIVE:
        raise ActivationLocked(
            f'{strategy_id} @ {ticker} 正在运行中，不能直接修改。请先暂停再编辑——'
            f'资金、重放起点、参数任何一项变动都可能让信号反向。')

    if mode == MODE_AUTO:
        if wf_verdict not in AUTO_ALLOWED_VERDICTS:
            raise ValueError(
                f'自动下单要求 walkforward 判定为 {"/".join(AUTO_ALLOWED_VERDICTS)}，'
                f'当前为 {wf_verdict or "无"}。请先跑 walkforward 并通过后再启用自动。')
        if not max_order_value or max_order_value <= 0:
            raise ValueError('自动下单必须设置单笔金额上限（max_order_value）')
        if not max_orders_per_day or max_orders_per_day <= 0:
            raise ValueError('自动下单必须设置每日下单笔数上限（max_orders_per_day）')
        # 不知道实际持仓就无法判断一笔卖单是平仓还是**开空**。模拟仓位与实际持仓
        # 不一致时（你没从回测起点开始跟），照单执行会裸卖空。
        if (holding_shares or 0) < 0:
            raise ValueError('持股数不能为负')
        if (available_cash or 0) <= 0 and (holding_shares or 0) <= 0:
            raise ValueError('自动下单必须填写实际持股数或可用资金，否则信号与你的账户无关')
        if not replay_start:
            raise ValueError('自动下单必须指定重放起点（replay_start）——'
                             '起点不同会走出不同的交易史，进而给出不同甚至相反的信号')

    with get_conn() as conn:
        conn.execute('''
            INSERT INTO strategy_activations
                (strategy_id, strategy_version, ticker, config_name, config_version,
                 params, mode, status, wf_job_id, wf_verdict, backtest_id,
                 ib_account, max_order_value, max_orders_per_day, whitelist,
                 holding_shares, available_cash, replay_start, updated_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?, datetime('now'))
            ON CONFLICT (strategy_id, ticker) DO UPDATE SET
                strategy_version = excluded.strategy_version,
                config_name = excluded.config_name,
                config_version = excluded.config_version,
                params = excluded.params,
                mode = excluded.mode,
                -- 调用方没显式指定就沿用原状态。写死 excluded.status 会让
                -- 「暂停 → 编辑 → 保存」在保存那一下自动恢复运行。
                status = COALESCE(?, strategy_activations.status),
                wf_job_id = excluded.wf_job_id,
                wf_verdict = excluded.wf_verdict,
                backtest_id = excluded.backtest_id,
                ib_account = excluded.ib_account,
                max_order_value = excluded.max_order_value,
                max_orders_per_day = excluded.max_orders_per_day,
                whitelist = excluded.whitelist,
                holding_shares = excluded.holding_shares,
                available_cash = excluded.available_cash,
                replay_start = excluded.replay_start,
                updated_at = datetime('now')
        ''', (strategy_id, strategy_version, ticker, config_name, config_version,
              json.dumps(params, ensure_ascii=False), mode,
              status or STATUS_ACTIVE,          # 新建时的初始状态
              wf_job_id, wf_verdict, backtest_id, ib_account,
              max_order_value, max_orders_per_day, whitelist,
              int(holding_shares or 0), float(available_cash or 0.0), replay_start,
              status))                          # 更新时：None → 沿用原状态
        conn.commit()
    logger.info('策略启用：%s @ %s mode=%s account=%s wf=%s',
                strategy_id, ticker, mode, ib_account, wf_verdict)
    return get_activation(strategy_id, ticker)


def get_activation(strategy_id: str, ticker: str) -> Optional[Dict[str, Any]]:
    init_activation_tables()
    with get_conn() as conn:
        row = conn.execute(
            f'SELECT {",".join(_COLS)} FROM strategy_activations '
            'WHERE strategy_id = ? AND ticker = ?', (strategy_id, ticker)).fetchone()
    return _row_to_dict(row, _COLS) if row else None


def list_activations(only_active: bool = False) -> List[Dict[str, Any]]:
    init_activation_tables()
    sql = f'SELECT {",".join(_COLS)} FROM strategy_activations'
    if only_active:
        sql += f" WHERE status = '{STATUS_ACTIVE}'"
    sql += ' ORDER BY strategy_id, ticker'
    with get_conn() as conn:
        rows = conn.execute(sql).fetchall()
    return [_row_to_dict(r, _COLS) for r in rows]


def set_status(strategy_id: str, ticker: str, status: str) -> None:
    if status not in (STATUS_ACTIVE, STATUS_PAUSED):
        raise ValueError(f'未知状态 {status!r}')
    init_activation_tables()
    with get_conn() as conn:
        conn.execute("UPDATE strategy_activations SET status = ?, updated_at = datetime('now') "
                     'WHERE strategy_id = ? AND ticker = ?', (status, strategy_id, ticker))
        conn.commit()
    logger.info('策略 %s @ %s 状态改为 %s', strategy_id, ticker, status)


def delete_activation(strategy_id: str, ticker: str) -> None:
    init_activation_tables()
    with get_conn() as conn:
        conn.execute('DELETE FROM strategy_activations WHERE strategy_id = ? AND ticker = ?',
                     (strategy_id, ticker))
        conn.commit()
    logger.info('策略 %s @ %s 已停用并删除', strategy_id, ticker)


# ── 自动下单流水 ──────────────────────────────────────────

def count_orders_today(activation_id: int, day: Optional[str] = None) -> int:
    """当日**已提交**的下单笔数。被风控拒绝的不计入，否则一次误判会连带锁死当天。"""
    init_activation_tables()
    day = day or date.today().isoformat()
    with get_conn() as conn:
        row = conn.execute(
            "SELECT COUNT(*) FROM auto_orders "
            "WHERE activation_id = ? AND trade_date = ? AND status = 'placed'",
            (activation_id, day)).fetchone()
    return int(row[0]) if row else 0


def record_order(activation_id: int, ticker: str, action: str, qty: int,
                 status: str, limit_price: Optional[float] = None,
                 ib_account: Optional[str] = None, ib_order_id: Optional[int] = None,
                 reason: str = '', day: Optional[str] = None) -> int:
    """记一条下单流水（含被拒绝的）。返回流水 id。

    被风控拒绝的也要落库：否则"今天为什么没下单"这种问题只能靠翻日志，
    而日志会滚动丢失。
    """
    init_activation_tables()
    with get_conn() as conn:
        cur = conn.execute('''
            INSERT INTO auto_orders
                (activation_id, trade_date, ticker, action, qty, limit_price,
                 ib_account, ib_order_id, status, reason)
            VALUES (?,?,?,?,?,?,?,?,?,?)
        ''', (activation_id, day or date.today().isoformat(), ticker, action, qty,
              limit_price, ib_account, ib_order_id, status, reason))
        conn.commit()
        return int(cur.lastrowid)


def recent_orders(limit: int = 50, activation_id: Optional[int] = None) -> List[Dict[str, Any]]:
    init_activation_tables()
    cols = ('id', 'activation_id', 'trade_date', 'ticker', 'action', 'qty',
            'limit_price', 'ib_account', 'ib_order_id', 'status', 'reason', 'created_at')
    sql = f'SELECT {",".join(cols)} FROM auto_orders'
    args: tuple = ()
    if activation_id is not None:
        sql += ' WHERE activation_id = ?'
        args = (activation_id,)
    sql += ' ORDER BY id DESC LIMIT ?'
    with get_conn() as conn:
        rows = conn.execute(sql, args + (limit,)).fetchall()
    return [dict(zip(cols, r)) for r in rows]
