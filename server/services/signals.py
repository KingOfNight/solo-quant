"""运行中信号策略的统一视图（供 /api/signals 使用）。

三个信号脚本各自的返回结构完全不同（择时的给"买/卖/观望"，仓位管理的给
占比与调仓清单），这里归一成同一形状供前端渲染，但**保留 kind 字段区分两类**：
它们的建议性质不同，混成一个无差别列表会让人把"占比 30%"读成"买入信号"。

计算很快（实测三个合计约 0.3s），故每次请求现算，不做缓存——缓存会引入
"页面显示的是几分钟前的状态"这类难排查的错觉。

依赖方向：server → crawler → scripts，与既有 strategy_db.py 一致。
"""
from typing import Any, Dict, List

from crawler.core.signal_tasks import _last_trading_day, _scripts_on_path
from crawler.db.settings import notify_enabled

#: 展示顺序即重要性顺序：仓位管理是常态操作，择时信号多数日子是"观望"
_KIND_TIMING = 'timing'          # 择时：给买/卖/观望
_KIND_POSITION = 'position'      # 仓位管理：给占比与调仓清单


def _fmt_pct(v, digits=1, sign=False):
    if v is None:
        return '—'
    return f'{v * 100:+.{digits}f}%' if sign else f'{v * 100:.{digits}f}%'


def _allocation() -> Dict[str, Any]:
    from allocation_signal import BAND, NAMES, TARGETS, compute
    out = {'key': 'allocation', 'name': '固定配比·再平衡',
           'kind': _KIND_POSITION, 'notify_key': 'notify.allocation', 'headline': '当前占比',
           'note': f'任一标的偏离目标超过 {BAND * 100:.0f} 个百分点才推送调仓清单，平时不发。',
           'items': []}
    r = compute()
    if not r['ok']:
        out['items'] = [{'ticker': t, 'name': NAMES[t], 'ok': False, 'reason': r['reason']} for t in TARGETS]
        return out
    if r['first']:
        out['note'] = f"还没有持仓记录，下面是按本金 ¥{r['total']:,.0f} 估算的建仓方案。{out['note']}"
    for t, goal in TARGETS.items():
        d = r['trades'].get(t, 0)
        out['items'].append({
            'ticker': t, 'name': NAMES[t], 'ok': True, 'date': r['date'], 'price': r['prices'][t],
            'action': 'rebalance' if d else 'hold', 'action_label': _fmt_pct(r['weights'][t], 1),
            'detail': [
                {'label': '目标', 'value': _fmt_pct(goal, 0)},
                {'label': '偏离', 'value': f"{(r['weights'][t] - goal) * 100:+.1f} 点"},
                {'label': '持有', 'value': f"{r['shares'][t]:,}"},
            ],
            'suggestion': (f"{'买入' if d > 0 else '卖出'} {abs(d):,} ≈ ¥{abs(d) * r['prices'][t]:,.0f}"
                           if d else '不用动'),
        })
    return out


def _mean_reversion() -> Dict[str, Any]:
    from next_day_signal_bt import compute_signals
    items = []
    for r in compute_signals():
        cfg = r['cfg']
        snap = r.get('snapshot')
        if snap is None:
            items.append({'ticker': cfg['ticker'], 'name': cfg['name'],
                          'ok': False, 'reason': '无数据'})
            continue
        # 卖出只在模型持仓时出现；持仓未触发离场是「持有」，不再与空仓的「观望」混为一谈
        action = ('buy' if r['enter'] else 'sell' if r['exit']
                  else 'hold' if r['in_pos'] else 'watch')
        detail = [
            {'label': 'BB下轨', 'value': f"{snap['bb_low']:.3f}"},
            {'label': 'BB中轨', 'value': f"{snap['bb_mid']:.3f}"},
            {'label': 'RSI', 'value': f"{snap['rsi']:.1f}"},
        ]
        if snap.get('trend_ma') is not None:
            detail.append({'label': f"MA{cfg['trend_period']}", 'value': f"{snap['trend_ma']:.3f}"})
        if r['in_pos']:
            ep = snap.get('entry_price')
            detail.append({'label': '模型持仓',
                           'value': f"{snap['entry_date']} 建仓" + (f' @{ep:.3f}' if ep else '')})
        else:
            detail.append({'label': '模型持仓', 'value': '空仓'})
        items.append({
            'ticker': cfg['ticker'], 'name': cfg['name'], 'ok': True,
            'date': snap['date'], 'price': snap['close'],
            'action': action,
            'action_label': {'buy': '买入', 'sell': '卖出', 'hold': '持有',
                             'watch': '观望'}[action],
            'detail': detail, 'suggestion': None,
        })
    return {'key': 'mean_reversion', 'name': '均值回归(BB+RSI)',
            'kind': _KIND_TIMING, 'notify_key': 'notify.mean_reversion',
            'headline': '信号', 'items': items}


def _deep_grid() -> Dict[str, Any]:
    from grid_signal import compute_signals
    items = []
    for r in compute_signals():
        cfg = r['cfg']
        if not r.get('snapshot'):
            items.append({'ticker': cfg['ticker'], 'name': cfg['name'],
                          'ok': False, 'reason': '无数据'})
            continue
        label = {'buy': '补一档', 'sell': '卖一档', 'watch': '观望'}[r['signal']]
        items.append({
            'ticker': cfg['ticker'], 'name': cfg['name'], 'ok': True,
            'date': r['date'], 'price': r['close'],
            'action': r['signal'], 'action_label': label,
            'detail': [
                {'label': '参考价', 'value': f"{r['ref']:.3f}"},
                {'label': '持仓档', 'value': f"{r['n_lots']}/{r['max_tranches']}"},
                {'label': '补仓价', 'value': f"{r['buy_trigger']:.3f}"},
                {'label': '卖出价', 'value': f"{r['sell_trigger']:.3f}"},
            ],
            'suggestion': None,
        })
    return {'key': 'deep_grid', 'name': '深跌网格补仓',
            'kind': _KIND_TIMING, 'notify_key': 'notify.deep_grid',
            'headline': '信号', 'items': items}


#: 计算器按展示顺序排列
_BUILDERS = (_allocation, _mean_reversion, _deep_grid)


def live_signals() -> Dict[str, Any]:
    """全部运行中信号策略的当前状态。

    单个策略算失败不拖垮整页：失败的那条带 error 返回，其余照常显示。
    数据新鲜度按最近 A 股交易日判定，避免周末/节假日误报过期。
    """
    import datetime

    _scripts_on_path()
    reference_day = _last_trading_day(datetime.date.today().strftime('%Y-%m-%d'))

    strategies: List[Dict[str, Any]] = []
    for build in _BUILDERS:
        try:
            s = build()
        except Exception as e:                     # 逐个隔离，见 docstring
            strategies.append({'key': build.__name__.strip('_'), 'name': build.__name__,
                               'kind': _KIND_TIMING, 'notify_key': '', 'items': [],
                               'error': f'{type(e).__name__}: {e}'})
            continue
        dates = [i['date'] for i in s['items'] if i.get('ok')]
        s['signal_date'] = max(dates) if dates else None
        s['stale'] = bool(dates) and s['signal_date'] < reference_day
        s['notify_enabled'] = notify_enabled(s['notify_key']) if s['notify_key'] else False
        strategies.append(s)

    return {'reference_day': reference_day, 'strategies': strategies}


def push_now() -> Dict[str, Any]:
    """立即执行一次推送（尊重各自的推送开关）。返回每个任务是否被推送。

    复用 signal_tasks 里定时任务用的同一批函数——若这里另写一套，页面上"推一次"
    与 17:00 自动推的内容就可能不一致，那种偏差极难察觉。
    """
    from crawler.core import signal_tasks

    tasks = [
        ('allocation', 'notify.allocation',
         lambda: signal_tasks.allocation_signals_update(force=True)),
        ('mean_reversion', 'notify.mean_reversion', signal_tasks.signals_update),
        ('deep_grid', 'notify.deep_grid', signal_tasks.grid_signals_update),
    ]
    results = {}
    for key, flag, fn in tasks:
        if not notify_enabled(flag):
            results[key] = 'skipped_disabled'
            continue
        try:
            fn()                                   # 内部自行捕获异常并记日志
            results[key] = 'sent'
        except Exception as e:
            results[key] = f'error: {type(e).__name__}'
    return {'results': results}
