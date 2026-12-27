"""已启用策略的**运行时视图**：这条配置现在到底在拿什么参数、什么资金、
什么版本的代码在跑。

**为什么需要单独一层**：`strategy_activations` 里存的是「启用时填了什么」，
而真正生效的是另一回事——

  - 参数：执行器用的是「策略默认值 ⊕ 启用快照」。用空快照启用的策略在页面上
    会显示成"没有参数"，它却正带着一整套默认值在跑。
  - 资金：喂给 cerebro 的是 `可用资金 + 持股 × 最新价`，不是表里任何一个字段。
  - 版本：`strategy_version` 是启用时记下的，而加载器按 status='active' 取最新，
    两者可以完全不同。

这三项都得算，算法必须与执行器同源（capital 直接复用 executor.replay_capital，
版本走 strategy_loader.resolve_active），否则页面上写着一个数、实盘按另一个数
出信号，比不显示更糟。
"""
from typing import Any, Dict, List, Optional

from crawler.common.logger import get_logger

logger = get_logger(__name__)


def _price_facts(ticker: str, replay_start: Optional[str]) -> Dict[str, Any]:
    """重放实际会读到的数据区间与最新价。

    与执行器读的是同一张表、同一个起点条件（见 executor._load_signal 的
    query_prices 调用），只是不把整个 DataFrame 拉出来。
    """
    from crawler.db.database import get_conn
    sql = ('SELECT MIN(datetime), MAX(datetime), COUNT(*) FROM stock_prices '
           "WHERE ticker = ? AND interval = '1d'")
    args: list = [ticker]
    if replay_start:
        sql += ' AND datetime >= ?'
        args.append(replay_start)
    with get_conn() as conn:
        row = conn.execute(sql, args).fetchone()
        if not row or not row[2]:
            return {'start': None, 'end': None, 'bars': 0, 'last_price': None}
        last = conn.execute(
            'SELECT close FROM stock_prices '
            "WHERE ticker = ? AND interval = '1d' AND datetime = ?",
            (ticker, row[1])).fetchone()
    return {'start': row[0], 'end': row[1], 'bars': int(row[2]),
            'last_price': float(last[0]) if last and last[0] is not None else None}


def runtime_of(activation: Dict[str, Any]) -> Dict[str, Any]:
    """单条配置的运行时视图。**任何一步失败都如实返回 error 而不是空值**——
    "算不出来"和"没有参数"必须能分辨，后者会让人以为一切正常。
    """
    import os
    import sys
    embt = os.path.join(os.path.dirname(os.path.dirname(
        os.path.dirname(os.path.abspath(__file__)))), 'em-backtrader')
    if embt not in sys.path:
        sys.path.insert(0, embt)

    sid = activation['strategy_id']
    out: Dict[str, Any] = {
        'params_effective': [], 'strategy_version_running': None,
        'capital': None, 'capital_note': '', 'capital_is_fallback': False,
        'data': {}, 'error': None,
    }

    facts = _price_facts(activation['ticker'], activation.get('replay_start'))
    out['data'] = facts

    from ib_connect.executor import replay_capital
    cap = replay_capital(activation.get('holding_shares'),
                         activation.get('available_cash'), facts['last_price'])
    out['capital'] = cap['capital']
    out['capital_note'] = cap['note']
    out['capital_is_fallback'] = cap['is_fallback']
    if facts['bars'] == 0:
        # 没有行情就跑不起来。这不是"今天没信号"，必须让人在页面上直接看见。
        out['error'] = (f'自 {activation.get("replay_start") or "全部历史"} 起'
                        f'没有 {activation["ticker"]} 的日线数据，策略无法运行')
        return out

    try:
        from strategy_loader import effective_params, load_strategy_cls, resolve_active
        _, version = resolve_active(sid)
        out['strategy_version_running'] = version
        cls = load_strategy_cls(sid)
        out['params_effective'] = effective_params(cls, activation.get('params') or {})
    except Exception as e:
        logger.warning('%s: 运行时视图取参数失败（%s）', sid, e)
        out['error'] = f'策略加载失败：{e}'
    return out


def with_runtime(activations: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """给每条配置挂上 runtime。单条失败不影响其余——一个坏配置不该让整页空白。

    不在这里重放信号：那要把整段历史跑一遍（单标的约 0.2s），列表页会被拖慢。
    信号另走按需接口。
    """
    for a in activations:
        try:
            a['runtime'] = runtime_of(a)
        except Exception as e:
            logger.exception('%s @ %s: 运行时视图构建失败', a['strategy_id'], a['ticker'])
            a['runtime'] = {'params_effective': [], 'strategy_version_running': None,
                            'capital': None, 'capital_note': '', 'data': {},
                            'capital_is_fallback': False,
                            'error': f'{type(e).__name__}: {e}'}
    return activations
