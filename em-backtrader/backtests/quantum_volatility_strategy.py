import backtrader as bt

import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from framework import strategy, run_strategy_cli
from strategies.quantum_volatility import (
    NAME, PARAMS, should_enter_long, should_exit_long, position_size,
)


@strategy(NAME, **PARAMS)
class QuantumVolatilityStrategy(bt.Strategy):

    def log(self, txt, dt=None):
        dt = dt or self.datas[0].datetime.date(0)
        print(f'{dt.isoformat()}, {txt}')

    def __init__(self):
        self.dataclose = self.datas[0].close
        self.order = None
        self.buyprice = None
        self.buycomm = None

        self.boll = bt.indicators.BollingerBands(
            self.datas[0], period=self.params.bb_period, devfactor=self.params.bb_std
        )
        # bt.indicators.ATR 默认使用 SmoothedMovingAverage(=Wilder RMA)，
        # 与 strategies.quantum_volatility.wilder_atr 算法一致。
        self.atr = bt.indicators.ATR(self.datas[0], period=self.params.atr_period)

    def notify_order(self, order):
        if order.status in [order.Submitted, order.Accepted]:
            return

        if order.status == order.Completed:
            if order.isbuy():
                self.log(
                    f'BUY EXECUTED, Price: {order.executed.price:.2f}, '
                    f'Cost: {order.executed.value:.2f}, Comm: {order.executed.comm:.2f}'
                )
                self.buyprice = order.executed.price
                self.buycomm = order.executed.comm
            else:
                self.log(
                    f'SELL EXECUTED, Price: {order.executed.price:.2f}, '
                    f'Cost: {order.executed.value:.2f}, Comm: {order.executed.comm:.2f}'
                )
        elif order.status in [order.Canceled, order.Margin, order.Rejected]:
            self.log('Order Canceled/Margin/Rejected')

        self.order = None

    def notify_trade(self, trade):
        if not trade.isclosed:
            return
        self.log(f'OPERATION PROFIT, GROSS {trade.pnl:.2f}, NET {trade.pnlcomm:.2f}')

    def next(self):
        if self.order:
            return

        close_now = self.dataclose[0]
        close_prev = self.dataclose[-1]

        if not self.position:
            if should_enter_long(close_now, close_prev,
                                 self.boll.top[0], self.boll.top[-1]):
                shares = position_size(
                    equity=self.broker.getvalue(),
                    atr=self.atr[0],
                    close=close_now,
                    risk_pct=self.params.risk_pct,
                )
                if shares > 0:
                    self.log(f'BUY CREATE, {close_now:.2f}, size={shares}')
                    self.order = self.buy(size=shares)
        else:
            if should_exit_long(close_now, self.boll.mid[0]):
                self.log(f'SELL CREATE, {close_now:.2f}')
                self.order = self.sell(size=self.position.size)


if __name__ == '__main__':
    run_strategy_cli(QuantumVolatilityStrategy)
