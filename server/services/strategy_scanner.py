"""扫描策略目录，自动发现 @strategy 装饰的策略类。"""

import importlib.util
import os
import sys
from typing import List, NamedTuple


class StrategyInfo(NamedTuple):
    strategy_id: str
    name: str
    script_path: str  # 相对于项目根目录
    params_schema: list  # [{"arg": ..., "type": ..., "default": ..., ...}, ...]
    strategy_cls: type  # 策略类引用


def scan_strategies(directory: str, project_root: str = None) -> List[StrategyInfo]:
    """扫描指定目录下所有 .py 文件，返回带 __param_schema__ 的策略类信息。"""
    if project_root is None:
        project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    abs_dir = os.path.join(project_root, directory) if not os.path.isabs(directory) else directory
    results = []

    if not os.path.isdir(abs_dir):
        return results

    for filename in sorted(os.listdir(abs_dir)):
        if not filename.endswith('.py') or filename.startswith('_'):
            continue

        filepath = os.path.join(abs_dir, filename)
        module_name = f'_scan_{filename[:-3]}'

        try:
            spec = importlib.util.spec_from_file_location(module_name, filepath)
            if spec is None or spec.loader is None:
                continue
            module = importlib.util.module_from_spec(spec)
            sys.modules[module_name] = module
            spec.loader.exec_module(module)
        except Exception:
            continue
        finally:
            sys.modules.pop(module_name, None)

        for attr_name in dir(module):
            obj = getattr(module, attr_name)
            if (isinstance(obj, type)
                    and hasattr(obj, '__param_schema__')
                    and hasattr(obj, '__strategy_id__')):
                rel_path = os.path.relpath(filepath, project_root)
                results.append(StrategyInfo(
                    strategy_id=obj.__strategy_id__,
                    name=obj.__strategy_name__,
                    script_path=rel_path,
                    params_schema=obj.__param_schema__,
                    strategy_cls=obj,
                ))

    return results
