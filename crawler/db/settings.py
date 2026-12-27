"""运行期开关的持久化存储（键值表）。

**为什么放在 crawler/db 而不是 server/services**：读这些开关的是 scheduler
（crawler 进程），写的是 Web（server 进程），两者是独立进程。既有依赖方向是
server → crawler（server/services/strategy_db.py 就直接用 crawler.db.database），
反过来会让爬虫依赖用户管理模块。故存储层归 crawler，server 只做 HTTP 外壳。

同一个 quant.db 已开 WAL + busy_timeout，跨进程读写安全。
"""
from typing import Dict, Optional

from crawler.common.logger import get_logger
from crawler.db.database import get_conn

logger = get_logger(__name__)

#: 通知开关的键 → (人读名称, 默认值)。**默认全开**——开关是为了让人主动静音，
#: 不该因为新装机器没有这张表就静默停推，那种失效最难察觉。
NOTIFY_FLAGS: Dict[str, tuple] = {
    'notify.mean_reversion': ('均值回归信号', True),
    'notify.deep_grid': ('深跌网格信号', True),
    'notify.allocation': ('固定配比·调仓提醒', True),
    'notify.data_correctness': ('数据正确性告警', True),
}


def init_settings_table() -> None:
    """建表（幂等）。各读写入口自行调用，无需在启动流程里额外挂一步。"""
    with get_conn() as conn:
        conn.execute('''
            CREATE TABLE IF NOT EXISTS app_settings (
                key        TEXT PRIMARY KEY,
                value      TEXT NOT NULL,
                updated_at TEXT NOT NULL DEFAULT (datetime('now'))
            )
        ''')
        conn.commit()


def get_bool(key: str, default: bool = True) -> bool:
    """读布尔开关。表不存在、键缺失、值非法一律回落 default 并记日志。

    读失败**不静默返回 False**：那会让推送悄悄停掉，而使用者以为一切正常。
    """
    try:
        init_settings_table()
        with get_conn() as conn:
            row = conn.execute('SELECT value FROM app_settings WHERE key = ?', (key,)).fetchone()
    except Exception as e:
        logger.warning('读取开关 %s 失败（%s），按默认值 %s 处理', key, e, default)
        return default
    if row is None:
        return default
    val = str(row[0]).strip().lower()
    if val in ('1', 'true', 'on', 'yes'):
        return True
    if val in ('0', 'false', 'off', 'no'):
        return False
    logger.warning('开关 %s 的值 %r 无法解析，按默认值 %s 处理', key, row[0], default)
    return default


def set_bool(key: str, value: bool) -> None:
    set_value(key, '1' if value else '0')


def get_value(key: str) -> Optional[str]:
    """读原始字符串值。表不存在、键缺失、读失败一律返回 None，降级由调用方决定。"""
    try:
        init_settings_table()
        with get_conn() as conn:
            row = conn.execute('SELECT value FROM app_settings WHERE key = ?', (key,)).fetchone()
    except Exception as e:
        logger.warning('读取 %s 失败（%s）', key, e)
        return None
    return None if row is None else str(row[0])


def set_value(key: str, value: str) -> None:
    init_settings_table()
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO app_settings (key, value, updated_at) VALUES (?, ?, datetime('now')) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
            (key, value))
        conn.commit()


def get_notify_flags() -> Dict[str, dict]:
    """全部通知开关的当前状态，供 API 直出。"""
    return {k: {'label': label, 'enabled': get_bool(k, default)}
            for k, (label, default) in NOTIFY_FLAGS.items()}


def set_notify_flag(key: str, enabled: bool) -> None:
    if key not in NOTIFY_FLAGS:
        raise KeyError(f'未知的通知开关：{key}')
    set_bool(key, enabled)
    logger.info('通知开关 %s（%s）已设为 %s', key, NOTIFY_FLAGS[key][0], '开' if enabled else '关')


def notify_enabled(key: str) -> bool:
    """推送前的门禁。未登记的键按开处理——宁可多推也不要静默漏推。"""
    if key not in NOTIFY_FLAGS:
        logger.warning('未登记的通知开关 %s，按开启处理', key)
        return True
    return get_bool(key, NOTIFY_FLAGS[key][1])
