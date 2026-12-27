import backtrader as bt

import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from framework import strategy, run_strategy_cli
from strategies.deep_grid import NAME, PARAMS, observe_ref, step_grid


@strategy(NAME, **PARAMS)
class DeepGridStrategy(bt.Strategy):
    """深跌网格补仓：每跌 grid_step 补一档、每涨 grid_step 卖一档（LIFO）。

    参考价 self.ref：空仓时跟踪高点；补一档后下移一格、卖一档后上移一格。
    单档股数按 lot_cash 折算；显式下单，不依赖 sizer。
    """

    def log(self, txt, dt=None):
        dt = dt or self.datas[0].datetime.date(0)
        print(f'{dt.isoformat()}, {txt}')

    def __init__(self):
        self.dataclose = self.datas[0].close
        self.order = None
        self.ref = None
        self.lots = []  # [(entry_price, shares), ...] LIFO

    def notify_order(self, order):
        if order.status in [order.Submitted, order.Accepted]:
            return
        if order.status == order.Completed:
            if order.isbuy():
                self.log(f'补仓 BUY {order.executed.price:.3f} x{order.executed.size}（持{len(self.lots)}档）')
            else:
                self.log(f'卖档 SELL {order.executed.price:.3f} x{abs(order.executed.size)}（剩{len(self.lots)}档）')
        elif order.status in [order.Canceled, order.Margin, order.Rejected]:
            # 买入被拒（子弹打光/保证金不足）→ 撤销刚记的这一档并回退参考价，
            # 使 self.lots 与券商实际持仓严格一致，避免"幽灵档"被后续误卖成做空。
            if order.isbuy() and self.lots:
                self.lots.pop()
                self.ref = self.ref / (1 - self.params.grid_step)
            self.log('订单取消/保证金不足/拒绝')
        self.order = None

    def notify_trade(self, trade):
        if trade.isclosed:
            self.log(f'一轮清仓 GROSS {trade.pnl:.2f} NET {trade.pnlcomm:.2f}')

    def next(self):
        if self.order:
            return
        p = self.dataclose[0]
        step = self.params.grid_step

        new_ref, new_lots, action = step_grid(
            self.ref, self.lots, p, step,
            int(self.params.max_tranches), self.params.lot_cash,
        )
        if action is None:
            self.ref = new_ref
        elif action[0] == 'buy':
            sh = action[1]
            # 现金预检（留 1% 缓冲覆盖佣金/次日成交跳空）：不够钱就当子弹打光，
            # 只推进观测参考价、不下单（配合 notify_order 的撤销兜底）。
            if self.broker.getcash() >= sh * p * 1.01:
                self.log(f'BUY CREATE {p:.3f} size={sh}')
                self.order = self.buy(size=sh)
                self.ref, self.lots = new_ref, new_lots
            else:
                self.ref = observe_ref(self.ref, self.lots, p)
        else:  # sell
            _, sh = action[1]
            self.log(f'SELL CREATE {p:.3f} size={sh}')
            self.order = self.sell(size=sh)
            self.ref, self.lots = new_ref, new_lots


if __name__ == '__main__':
    run_strategy_cli(DeepGridStrategy)
