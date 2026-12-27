"""自动下单风控闸门（纯函数，不碰 IB、不碰数据库）。

做成纯函数是刻意的：这是**唯一挡在真实资金前面的一层**，必须能被穷举测试。
一旦它依赖网络或数据库，就只能靠"跑一遍看看"来验证，而这层的失效方式恰恰是
那些平时跑不到的边界（数量算成负数、价格是 NaN、白名单大小写不一致……）。

四道闸门（全部由用户显式选定）：
  1. 标的白名单 —— 不在名单上的一律降级为手动提醒
  2. 禁用市价单 —— 只接受限价单，避免流动性差/跳空时以极差价格成交
  3. 单笔金额上限 —— 挡住数量计算错误导致的巨额订单
  4. 每日笔数上限 —— 挡住逻辑抖动或死循环导致的反复下单

约定：check_order 返回 (allowed, reason)。**reason 在拒绝时必须说明白是哪道闸门
以及具体数值**，否则线上被拦下时只能看到"被拒绝"，无从判断是配置太紧还是真有 bug。
"""
import math
from dataclasses import dataclass, field
from typing import Optional, Sequence, Tuple

#: A 股无法通过 IB 下单（见 DEPLOY_MACMINI.md）。带交易所后缀的代码一律禁止自动，
#: 否则会在启用时看似成功、到了下单那一刻才失败，而那时已是收盘后无人值守。
_CN_SUFFIXES = ('.SH', '.SZ', '.BJ')

ORDER_TYPE_LIMIT = 'LMT'


@dataclass(frozen=True)
class RiskLimits:
    """一个启用配置对应的风控参数。"""
    max_order_value: float
    max_orders_per_day: int
    whitelist: Sequence[str] = field(default_factory=tuple)
    allow_market_order: bool = False       # 默认禁用市价单

    def __post_init__(self):
        if self.max_order_value is None or self.max_order_value <= 0:
            raise ValueError('max_order_value 必须为正数')
        if self.max_orders_per_day is None or self.max_orders_per_day <= 0:
            raise ValueError('max_orders_per_day 必须为正整数')


def is_ib_tradable(ticker: str) -> bool:
    """该标的能否经 IB 下单。A 股不能——这是约束，不是配置。"""
    t = (ticker or '').strip().upper()
    return bool(t) and not t.endswith(_CN_SUFFIXES)


def normalize_ticker(ticker: str) -> str:
    return (ticker or '').strip().upper()


def check_order(ticker: str, action: str, qty: int, limit_price: Optional[float],
                order_type: str, limits: RiskLimits,
                orders_today: int, holding_shares: Optional[int] = None,
                available_cash: Optional[float] = None) -> Tuple[bool, str]:
    """逐道闸门检查。返回 (是否放行, 原因)。

    顺序有意为之：先判"根本不该走自动"的硬约束（标的不可交易、参数非法），
    再判可配置的额度类闸门。这样拒绝原因指向的是最根本的那个问题，
    而不是让人先去调额度、调完才发现标的压根不支持。
    """
    t = normalize_ticker(ticker)

    # ── 硬约束 ────────────────────────────────────
    if not t:
        return False, '标的代码为空'
    if not is_ib_tradable(t):
        return False, f'{t} 是 A 股，无法经 IB 下单，只能手动执行'
    if action not in ('BUY', 'SELL'):
        return False, f'非法交易方向 {action!r}（只接受 BUY/SELL）'
    if not isinstance(qty, int) or qty <= 0:
        return False, f'数量必须为正整数，收到 {qty!r}'

    # ── 闸门 1：白名单 ─────────────────────────────
    if limits.whitelist:
        allowed = {normalize_ticker(x) for x in limits.whitelist}
        if t not in allowed:
            return False, f'{t} 不在自动下单白名单内（白名单：{"、".join(sorted(allowed))}）'

    # ── 闸门 2：禁用市价单 ─────────────────────────
    if order_type != ORDER_TYPE_LIMIT and not limits.allow_market_order:
        return False, f'只允许限价单（LMT），收到 {order_type!r}'
    if order_type == ORDER_TYPE_LIMIT:
        # NaN 会让后面所有比较静默变成 False，等于绕过金额闸门——必须显式拦掉
        if limit_price is None or not math.isfinite(limit_price) or limit_price <= 0:
            return False, f'限价单必须给出有效限价，收到 {limit_price!r}'

    # ── 闸门 3：单笔金额上限 ───────────────────────
    value = qty * (limit_price or 0.0)
    if value > limits.max_order_value:
        return False, (f'单笔金额 {value:,.2f} 超过上限 {limits.max_order_value:,.2f}'
                       f'（{qty} 股 × {limit_price}）')

    # ── 闸门 4：每日笔数上限 ───────────────────────
    if orders_today >= limits.max_orders_per_day:
        return False, f'今日已下单 {orders_today} 笔，达到上限 {limits.max_orders_per_day}'

    # ── 闸门 5：不得意外做空 / 超买 ─────────────────
    # 信号来自把策略从历史起点重放，**模拟持仓未必等于你的实际持仓**。若模拟仓位
    # 说卖 330 股而你实际持有 0，照单执行就是裸卖空——这是纯粹的意外风险敞口，
    # 不是任何策略的本意。
    if action == 'SELL' and holding_shares is not None:
        if holding_shares <= 0:
            return False, f'实际持仓 0 股，卖出 {qty} 股会变成裸卖空'
        if qty > holding_shares:
            return False, (f'卖出 {qty} 股超过实际持仓 {holding_shares} 股，'
                           f'差额部分会变成卖空')
    if action == 'BUY' and available_cash is not None and value > available_cash:
        return False, f'买入需 {value:,.2f}，超过可用资金 {available_cash:,.2f}'

    return True, f'通过（金额 {value:,.2f}，今日第 {orders_today + 1} 笔）'


def check_connected_account(expected: str, connected: Sequence[str]) -> Tuple[bool, str]:
    """下单前核对：现在连着的到底是模拟盘还是实盘。返回 (是否放行, 原因)。

    端口只是约定，Gateway 里可以随意改；账户号才说明这笔单会落到哪里。
    IB 的模拟账户号以 DU 开头。取不到账户号时一律拒绝。
    """
    if not connected:
        return False, '取不到已连接的账户号，无法确认是模拟盘还是实盘'
    is_paper = [a.upper().startswith('DU') for a in connected]
    if expected == 'paper' and not all(is_paper):
        return False, '要求模拟盘，但当前连接的是实盘账户'
    if expected == 'live' and any(is_paper):
        return False, '要求实盘，但当前连接的是模拟账户'
    return True, ''


def limit_price_from(reference_price: float, action: str,
                     slippage_bps: float = 30.0) -> Optional[float]:
    """由参考价推限价：买单上浮、卖单下浮若干基点，提高成交概率又不失控。

    默认 30bp。**不用市价单**是用户选定的闸门，所以这里必须给得出一个可用限价；
    参考价非法时返回 None，由 check_order 拦下——绝不退化成市价单。
    """
    if reference_price is None or not math.isfinite(reference_price) or reference_price <= 0:
        return None
    adj = 1 + (slippage_bps / 10_000.0) * (1 if action == 'BUY' else -1)
    return round(reference_price * adj, 2)
