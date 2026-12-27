"""按 strategy_id 动态加载 bt.Strategy 子类。

**放在 em-backtrader 而不是 server/services**：加载策略这件事有三个调用方——
Web 回测（server 进程）、walkforward（server 进程）、自动下单执行器
（scheduler 所在的 crawler 进程）。放在 server 下会让后者反向依赖用户管理模块。
策略本来就住在这里，加载器跟着走是最短依赖。

直接读 strategy_definitions 表（建表逻辑在 crawler/db/database.py），
不经 server/services/strategy_db，同样是为了不产生反向依赖。
"""
import importlib.util
import os
import re
import sys
from typing import Any, Dict, List, Optional, Tuple

_HERE = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(_HERE)

#: 缓存键是 (strategy_id, 版本, 脚本 mtime) 而**不是** strategy_id。
#: 只按 id 缓存会让常驻进程（scheduler 一跑好几天）永远握着首次加载的那个类：
#: 策略改过版本、脚本改过内容，它照旧跑旧代码，而网页上显示的却是新版本号——
#: 「看到的」与「跑的」从此分家。带上版本与 mtime，改动自然触发重新加载。
_CLS_CACHE: dict = {}


def resolve_active(strategy_id: str) -> Tuple[str, Optional[int]]:
    """返回 (脚本绝对路径, 版本号)——**实际会被加载的那个版本**。

    展示层要显示"实际加载版本"必须走这个函数，与 load_strategy_cls 同源。
    各查各的迟早会出现「页面显示 v2、进程跑的是 v3」。
    """
    if PROJECT_ROOT not in sys.path:
        sys.path.insert(0, PROJECT_ROOT)
    from crawler.db.database import get_conn

    with get_conn() as conn:
        row = conn.execute(
            'SELECT script_path, version FROM strategy_definitions '
            "WHERE strategy_id = ? AND status = 'active' "
            'ORDER BY version DESC LIMIT 1', (strategy_id,)).fetchone()
        if row is None:
            # 没有 active 版本时退到最高版本：策略刚改过 schema、旧版被降级为
            # deprecated 的窗口期里，不该直接报"未知策略"
            row = conn.execute(
                'SELECT script_path, version FROM strategy_definitions '
                'WHERE strategy_id = ? ORDER BY version DESC LIMIT 1',
                (strategy_id,)).fetchone()
    if row is None:
        raise ValueError(f'未知策略：{strategy_id}（请先在策略页扫描）')
    script = row[0]
    if not os.path.isabs(script):
        script = os.path.join(PROJECT_ROOT, script)
    return script, row[1]


def load_strategy_cls(strategy_id: str, script_path: Optional[str] = None):
    """返回带 __param_schema__ 的 bt.Strategy 子类。"""
    if script_path:
        script, version = script_path, None
    else:
        script, version = resolve_active(strategy_id)
    if not os.path.exists(script):
        raise ValueError(f'{strategy_id}: 策略脚本不存在 {script}')

    key = (strategy_id, version, os.path.getmtime(script))
    if key in _CLS_CACHE:
        return _CLS_CACHE[key]

    if _HERE not in sys.path:
        sys.path.insert(0, _HERE)

    # 模块名带上版本与 mtime：backtrader 元类按 __module__ 在 sys.modules 里查类，
    # 用同一个模块名重复 exec_module 会产生同名不同身份的类，isinstance 会失效。
    # 每份代码各占一个模块名，新旧可以共存而互不冒充。
    suffix = re.sub(r'\W', '_', f'{version}_{key[2]:.0f}')
    modname = 'strat_' + strategy_id.replace('-', '_') + '__' + suffix
    spec = importlib.util.spec_from_file_location(modname, script)
    if spec is None or spec.loader is None:
        raise ValueError(f'{strategy_id}: 无法加载 {script}')
    module = importlib.util.module_from_spec(spec)
    sys.modules[modname] = module        # backtrader 元类按 __module__ 查 sys.modules
    spec.loader.exec_module(module)

    import backtrader as bt
    for obj in vars(module).values():
        if (isinstance(obj, type) and issubclass(obj, bt.Strategy)
                and hasattr(obj, '__param_schema__')):
            _CLS_CACHE[key] = obj
            return obj
    raise ValueError(f'{strategy_id}: 脚本中未找到带 __param_schema__ 的策略类')


def param_schema(strategy_cls) -> List[Dict[str, Any]]:
    return list(getattr(strategy_cls, '__param_schema__', []) or [])


def default_params(strategy_cls) -> dict:
    """策略参数的默认值，供调用方在用户未给全参数时补齐。"""
    return {p['arg']: p['default'] for p in param_schema(strategy_cls)}


def effective_params(strategy_cls, overrides: Optional[dict] = None) -> List[Dict[str, Any]]:
    """**真正会喂给策略的那组参数**，逐项标出是默认值还是被覆盖过。

    执行器算的是 `默认值 ⊕ 启用快照`（见 ib_connect/executor._load_signal）。
    页面若只渲染快照，用空快照启用的策略会显示成"没有参数"，而它实际正带着
    一整套默认值在跑——「看到的」必须就是「跑的」，所以合并放这里统一做。
    """
    ov = dict(overrides or {})
    out = []
    for p in param_schema(strategy_cls):
        arg = p['arg']
        has = arg in ov
        out.append({
            'arg': arg,
            'label': p.get('label', arg),
            'type': p.get('type'),
            'default': p.get('default'),
            'value': ov[arg] if has else p.get('default'),
            'overridden': has and ov[arg] != p.get('default'),
            'min': p.get('min'),
            'max': p.get('max'),
        })
    # 快照里有、schema 里没有的参数：策略不认识它，执行时会抛错。必须显式列出，
    # 否则表现为"某天起再也没有信号"而不是一条报错。
    for arg, val in ov.items():
        if not any(p['arg'] == arg for p in out):
            out.append({'arg': arg, 'label': arg, 'type': None, 'default': None,
                        'value': val, 'overridden': True, 'unknown': True,
                        'min': None, 'max': None})
    return out


def validate_params(strategy_cls, params: Optional[dict]) -> Optional[str]:
    """校验一组参数覆盖值。通过返回 None，否则返回中文错误信息。

    只查 schema 认识的名字与取值范围。**类型不做强转**：一个本该是 int 的参数
    收到 "3" 应当报错而不是被悄悄修好，否则错误会从存储层一路潜行到回测结果里。
    """
    schema = {p['arg']: p for p in param_schema(strategy_cls)}
    if not schema:
        return None                      # 策略没声明 schema，无从校验
    problems = []
    for arg, val in (params or {}).items():
        p = schema.get(arg)
        if p is None:
            problems.append(f'{arg}（策略无此参数，可选：{"、".join(sorted(schema))}）')
            continue
        if p.get('type') == 'bool':
            if not isinstance(val, bool):
                problems.append(f'{arg} 应为真/假，收到 {val!r}')
            continue
        if isinstance(val, bool) or not isinstance(val, (int, float)):
            problems.append(f'{arg} 应为数值，收到 {val!r}')
            continue
        if p.get('type') == 'int' and not float(val).is_integer():
            problems.append(f'{arg} 应为整数，收到 {val!r}')
            continue
        lo, hi = p.get('min'), p.get('max')
        if lo is not None and val < lo:
            problems.append(f'{arg}={val} 低于下限 {lo}')
        elif hi is not None and val > hi:
            problems.append(f'{arg}={val} 高于上限 {hi}')
    return '；'.join(problems) if problems else None


def validate_params_for(strategy_id: str, params: Optional[dict]) -> Optional[str]:
    """按 strategy_id 校验。**策略类加载不出来时返回 None（放行）而不是报错**：
    那属于"扫描没做/脚本缺失"，与参数对不对是两回事，用它挡住写入只会把一个
    无关故障伪装成参数错误。真正的兜底在执行器——那里会把失败如实报出来。
    """
    if not params:
        return None
    try:
        cls = load_strategy_cls(strategy_id)
    except Exception:
        return None
    return validate_params(cls, params)
