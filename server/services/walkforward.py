"""Walk-forward 服务：解析已注册策略 → 后台跑引擎 → 落库（app.db）。

引擎在 em-backtrader/walkforward.py（纯计算）；本层负责策略类解析、网格校验、
异步执行与持久化。
"""
import os
import sys
import threading
from typing import Dict, List, Optional

from server.config import PROJECT_ROOT
from server.services import walkforward_db as wf_db

_EMBT = os.path.join(PROJECT_ROOT, 'em-backtrader')


def _load_strategy_cls(strategy_id: str):
    """加载 bt.Strategy 子类。**转调 em-backtrader/strategy_loader，不自己实现。**

    这里原本有一份独立实现，连缓存都是独立的一份（且只按 strategy_id 索引，
    脚本改了也不会重新加载）。同一件事两套代码迟早分家——本项目已经在
    next_day_signal_bt.py 上吃过一次，live_signal.py 就是为了修那个才写的。
    """
    if _EMBT not in sys.path:
        sys.path.insert(0, _EMBT)
    from strategy_loader import load_strategy_cls
    return load_strategy_cls(strategy_id)


def _resolve_grid(cls, grid: Optional[Dict[str, list]]) -> Dict[str, list]:
    """校验/构造网格：None → 引擎默认；否则按 schema 校验参数名与类型并转型。"""
    from walkforward import default_grid, grid_combos, _cast  # noqa
    schema = {p['arg']: p for p in getattr(cls, '__param_schema__', [])}
    if not grid:
        return default_grid(cls.__param_schema__)
    clean: Dict[str, list] = {}
    for arg, values in grid.items():
        if arg not in schema:
            raise ValueError(f'未知参数: {arg}')
        if not isinstance(values, list) or not values:
            raise ValueError(f'参数 {arg} 的候选必须为非空列表')
        clean[arg] = [_cast(schema[arg], v) for v in values]
    grid_combos(clean)  # 触发组合数上限校验（>64 抛错）
    return clean


def _run_and_persist(job_id: int, cls, ticker: str, grid: Dict[str, list],
                     cash: float, commission: float):
    from walkforward import run_walkforward
    try:
        result = run_walkforward(cls, ticker, grid=grid, cash=cash, commission=commission)
        if result.get('error'):
            wf_db.fail_job(job_id, result['error'])
            return
        wf_db.complete_job(job_id, result['verdict'], result['summary'],
                           result['splits'], result['grid'])
    except Exception as e:
        wf_db.fail_job(job_id, str(e))


def start_walkforward(strategy_id: str, ticker: str, grid: Optional[Dict[str, list]] = None,
                      cash: float = 100_000.0, commission: float = 0.001) -> int:
    """校验 → 建 job（running）→ 后台线程跑引擎。返回 job_id。校验失败抛 ValueError。"""
    cls = _load_strategy_cls(strategy_id)
    resolved = _resolve_grid(cls, grid)
    job_id = wf_db.create_job(strategy_id, ticker, resolved, cash, commission)
    threading.Thread(
        target=_run_and_persist,
        args=(job_id, cls, ticker, resolved, cash, commission),
        daemon=True,
    ).start()
    return job_id


def get_job(job_id: int) -> Optional[dict]:
    return wf_db.get_job(job_id)


def list_jobs(strategy_id: Optional[str] = None) -> List[dict]:
    return wf_db.list_jobs(strategy_id)
