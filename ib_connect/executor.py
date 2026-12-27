"""已启用策略的信号执行：手动模式只提醒，自动模式经风控后下单。

分工（每一层都能单独验证，这是设计要点）：
    em-backtrader/live_signal  —— 策略今天要不要下单（跑策略本身，无两套实现）
    ib_connect/risk            —— 这笔单准不准下（纯函数，可穷举测试）
    本模块                      —— 串起来：取信号 → 过闸门 → 下单 → 落流水 → 通知

**风控是唯一路径，不是可选项**：place_order 在 ib_connect/client.py 里没有任何
防护，任何绕过本模块的调用都是裸奔。因此自动下单**只**应经由 execute_activation。

A 股（工行/招行）无法经 IB 下单，risk.is_ib_tradable 会拦下并降级为手动提醒——
在启用时就该拦住，但这里再兜一次底，因为启用配置可能是早先写入的。
"""
import os
import sys
from typing import Any, Dict, List, Optional

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)
_EMBT = os.path.join(PROJECT_ROOT, 'em-backtrader')
if _EMBT not in sys.path:
    sys.path.insert(0, _EMBT)

from crawler.common.logger import get_logger
from crawler.db import activations as act_db
from ib_connect.risk import ORDER_TYPE_LIMIT, RiskLimits, check_order, is_ib_tradable

logger = get_logger(__name__)

#: 限价相对参考价的偏移（基点）。买单上浮、卖单下浮，兼顾成交概率与价格可控。
_SLIPPAGE_BPS = 30.0


#: 未填持仓/资金时退回的虚构账户规模。信号会与你的实际账户无关，必须显式标注。
FALLBACK_CAPITAL = 100_000.0


def replay_capital(holding_shares, available_cash, last_price) -> Dict[str, Any]:
    """重放策略时喂给 cerebro 的**总资金**，以及它是怎么来的。

    返回 {capital, is_fallback, note}。

    单独抽出来是因为这个数会被两处使用：执行器（真正跑）和「运行中」页（展示）。
    各算各的必然漂移，而漂移的表现是页面上写着一个数、实际按另一个数出信号——
    正是这个功能要消除的问题。

    起始资金会改变整段交易史：实测招行深跌网格，起始 2 万时买不起前几档 →
    今日无信号；10 万则给出 SELL 330 股。所以这不是个展示用的估算值。
    """
    held = int(holding_shares or 0)
    cash = float(available_cash or 0.0)
    px = float(last_price or 0.0)
    capital = cash + held * px
    if capital <= 0:
        return {'capital': FALLBACK_CAPITAL, 'is_fallback': True,
                'note': f'未填持仓与资金，按虚构的 {FALLBACK_CAPITAL:,.0f} 重放——信号与你的账户无关'}
    return {'capital': capital, 'is_fallback': False,
            'note': f'可用资金 {cash:,.0f} + 持仓 {held:,} 股 × {px:,.2f}'}


class SignalUnavailable(Exception):
    """策略**没能跑起来**（脚本加载失败、参数非法、没有行情）。

    与「跑通了但今天不下单」必须分开。过去两者都返回 None，于是参数写错的
    表现是日志里一句"今日无下单意图"、Telegram 静默——你会以为策略在正常
    运行只是最近没信号，实际它已经连续数周一次都没跑起来。
    """


def _load_signal(activation: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """跑策略本身取今日下单意图。

    返回 None＝策略跑通了但今天没有下单意图。
    抛 SignalUnavailable＝根本没跑起来，调用方必须告警而不是当成"无信号"。
    """
    from crawler.db.database import query_prices
    from live_signal import extract_signal
    from strategy_loader import default_params, load_strategy_cls

    ticker = activation['ticker']
    try:
        cls = load_strategy_cls(activation['strategy_id'])
    except Exception as e:
        raise SignalUnavailable(f'策略加载失败：{e}') from e

    params = dict(default_params(cls))
    params.update(activation.get('params') or {})     # 启用时的快照覆盖默认值
    # 重放起点必须来自配置：实测同一天，从 2024 年起重放给出 SELL 330 股，
    # 从 2006 年起则无信号。不指定就等于随数据库里有多少历史而漂移。
    df = query_prices(ticker, start=activation.get('replay_start') or None,
                      interval='1d')
    if df is None or df.empty:
        raise SignalUnavailable(
            f'无行情数据（自 {activation.get("replay_start") or "全部历史"} 起）')

    # 用**你的**总资金重放，而不是默认的虚构 10 万。用错资金推出来的是
    # "另一个账户该怎么做"。计算与页面展示共用 replay_capital，避免两处漂移。
    held = int(activation.get('holding_shares') or 0)
    cap = replay_capital(held, activation.get('available_cash'),
                         float(df['close'].iloc[-1]))
    capital = cap['capital']
    try:
        sig = extract_signal(cls, df, ticker, params, cash=capital)
    except Exception as e:
        # 参数名写错、取值越界等都会在这里炸。**不能吞成"今日无信号"**
        raise SignalUnavailable(f'{type(e).__name__}: {e}') from e
    if sig:
        sig['capital'] = capital
        sig['replay_start'] = activation.get('replay_start')
        sig['held_actual'] = held
        # 模拟仓位 = "若你从回测起点起一直照此策略执行，现在该持有多少"。
        # 与实际持仓不符时，这条信号的数量对你未必适用——必须让人看见，而不是
        # 让他以为这是为他量身算的。
        sig['position_diverged'] = (sig.get('position') != held)
    return sig


def _limits_of(activation: Dict[str, Any], whitelist: List[str]) -> RiskLimits:
    return RiskLimits(
        max_order_value=float(activation['max_order_value']),
        max_orders_per_day=int(activation['max_orders_per_day']),
        whitelist=whitelist,
        allow_market_order=False,          # 用户选定：禁用市价单
    )


def _notify(text: str) -> None:
    """推 Telegram。未配置或失败都只记日志，绝不影响下单主流程。"""
    try:
        from utils.notifier import is_configured, send_message
        if not is_configured():
            logger.warning('Telegram 未配置，跳过通知')
            return
        send_message(text, parse_mode='HTML')
    except Exception:
        logger.exception('Telegram 通知失败（不影响已完成的下单）')


def execute_activation(activation: Dict[str, Any], place_order_fn=None) -> Dict[str, Any]:
    """处理单个启用配置。返回 {action, detail} 供调用方汇总。

    place_order_fn 可注入，便于测试与「只演练不下单」——签名
    (ticker, action, qty, limit_price, account) -> ib_order_id。
    """
    sid, ticker, mode = activation['strategy_id'], activation['ticker'], activation['mode']
    try:
        sig = _load_signal(activation)
    except SignalUnavailable as e:
        # 策略没跑起来。**必须告警**：静默会让"参数改坏了"表现为"最近没信号"，
        # 而后者看起来完全正常，可以潜伏到你某天想起来去翻日志为止。
        # 落进 auto_orders 而非另起一张表：那张表本来就是"这个 activation 今天
        # 发生了什么"的流水，日志会滚动丢失而它不会。手动模式同样记——手动策略
        # 跑不起来一样是故障。每天 17:00 会重复告警，这是有意的：故障没修好就
        # 该一直提醒，与看门狗"仅状态变化时告警"的取舍不同。
        act_db.record_order(activation['id'], ticker, 'ERROR', 0,
                            status='error', reason=f'信号未产生：{e}')
        _notify(f"🔴 <b>策略未能运行</b>\n<b>{sid}</b> @ <code>{ticker}</code>\n\n"
                f"{e}\n\n<i>这不是「今天没信号」，是策略压根没跑起来——"
                f"在修好之前它不会再产生任何信号。</i>")
        logger.error('%s @ %s 信号未产生：%s', sid, ticker, e)
        return {'action': 'error', 'detail': str(e)}
    if not sig:
        return {'action': 'no_signal', 'detail': '今日无下单意图'}

    head = (f"<b>{sid}</b> @ <code>{ticker}</code>\n"
            f"信号日 {sig['date']}　{sig['action']} {sig['size']:,} 股　"
            f"参考价 {sig['price']:.3f}\n"
            f"<i>按资金 ¥{sig.get('capital', 0):,.0f}"
            f"、自 {sig.get('replay_start') or '全部历史'} 重放</i>")
    if sig.get('position_diverged'):
        head += (f"\n⚠️ <b>模型持仓 {sig.get('position')} 股 ≠ 你填的 "
                 f"{sig.get('held_actual')} 股</b>，数量仅供参考")

    # ── 手动模式：只提醒 ──────────────────────────
    if mode == act_db.MODE_MANUAL:
        _notify(f"📌 <b>手动执行提醒</b>\n{head}\n\n<i>请自行在券商下单。</i>")
        logger.info('%s @ %s 手动提醒已推送：%s %s 股', sid, ticker, sig['action'], sig['size'])
        return {'action': 'manual_notified', 'detail': f"{sig['action']} {sig['size']}"}

    # ── 自动模式 ─────────────────────────────────
    if not is_ib_tradable(ticker):
        # 启用时本应拦下；这里兜底并降级为提醒，绝不静默丢弃信号
        _notify(f"⚠️ <b>无法自动下单</b>（A 股不支持 IB）\n{head}\n\n<i>已降级为手动提醒。</i>")
        act_db.record_order(activation['id'], ticker, sig['action'], sig['size'],
                            status='rejected', reason='A 股无法经 IB 下单')
        return {'action': 'downgraded_manual', 'detail': 'A 股不支持 IB 下单'}

    from ib_connect.risk import limit_price_from
    limit_price = limit_price_from(sig['price'], sig['action'], _SLIPPAGE_BPS)
    whitelist = [w.strip() for w in (activation.get('whitelist') or ticker).split(',') if w.strip()]
    limits = _limits_of(activation, whitelist)
    orders_today = act_db.count_orders_today(activation['id'])

    ok, reason = check_order(ticker, sig['action'], sig['size'], limit_price,
                             ORDER_TYPE_LIMIT, limits, orders_today,
                             holding_shares=int(activation.get('holding_shares') or 0),
                             available_cash=float(activation.get('available_cash') or 0.0))
    if not ok:
        act_db.record_order(activation['id'], ticker, sig['action'], sig['size'],
                            status='rejected', limit_price=limit_price,
                            ib_account=activation['ib_account'], reason=reason)
        _notify(f"🛑 <b>自动下单被风控拦下</b>\n{head}\n\n原因：{reason}")
        logger.warning('%s @ %s 风控拦下：%s', sid, ticker, reason)
        return {'action': 'rejected', 'detail': reason}

    account = activation['ib_account']
    try:
        order_id = (place_order_fn or _place_order_ib)(
            ticker, sig['action'], sig['size'], limit_price, account)
    except Exception as e:
        act_db.record_order(activation['id'], ticker, sig['action'], sig['size'],
                            status='error', limit_price=limit_price,
                            ib_account=account, reason=f'{type(e).__name__}: {e}')
        _notify(f"❌ <b>下单失败</b>\n{head}\n\n错误：{type(e).__name__}: {e}")
        logger.exception('%s @ %s 下单失败', sid, ticker)
        return {'action': 'error', 'detail': str(e)}

    act_db.record_order(activation['id'], ticker, sig['action'], sig['size'],
                        status='placed', limit_price=limit_price,
                        ib_account=account, ib_order_id=order_id, reason=reason)
    _notify(f"✅ <b>已自动下单</b>（{account}）\n{head}\n"
            f"限价 {limit_price:.2f}　订单号 {order_id}\n\n<i>{reason}</i>")
    logger.info('%s @ %s 已下单 %s %s 股 @ %.2f（%s，订单 %s）',
                sid, ticker, sig['action'], sig['size'], limit_price, account, order_id)
    return {'action': 'placed', 'detail': f"#{order_id} {sig['action']} {sig['size']}"}


def _place_order_ib(ticker: str, action: str, qty: int,
                    limit_price: float, account: str) -> int:
    """真正下单。**只在这里连 IB**，其余逻辑都不依赖网络。

    用 get_client 的共享连接而非自建：同一 client_id 重复连接会被 IB Gateway 拒绝，
    而本进程的 IB 数据源可能已经持有连接。连接由它统一管理，这里不负责断开。
    """
    from ib_connect.client import get_client, make_contract
    from ib_connect.config import load_ib_config
    from ib_connect.risk import check_connected_account

    # 默认账户设成 paper 的实例等于锁住实盘：某条启用配置选了 live 也不动用真钱
    default_account = load_ib_config().account
    if account == 'live' and default_account != 'live':
        raise RuntimeError(f'拒绝下单：本实例的默认账户是 {default_account}，'
                           f'不允许实盘下单（由 IB_ACCOUNT 决定）')

    cfg = load_ib_config(account=account)
    client = get_client(cfg.host, cfg.port, cfg.client_id)
    ok, reason = check_connected_account(account, client.get_accounts())
    if not ok:
        raise RuntimeError(f'拒绝下单：{reason}')
    contract = make_contract(ticker)
    return client.place_order(contract, action, qty,
                              order_type=ORDER_TYPE_LIMIT, price=limit_price)


def run_all(place_order_fn=None) -> List[Dict[str, Any]]:
    """处理全部**启用中**的配置。单个失败不影响其余。"""
    out = []
    for a in act_db.list_activations(only_active=True):
        try:
            res = execute_activation(a, place_order_fn=place_order_fn)
        except Exception as e:
            logger.exception('%s @ %s 执行异常', a['strategy_id'], a['ticker'])
            res = {'action': 'error', 'detail': f'{type(e).__name__}: {e}'}
        res.update(strategy_id=a['strategy_id'], ticker=a['ticker'], mode=a['mode'])
        out.append(res)
    return out
