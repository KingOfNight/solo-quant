from __future__ import (absolute_import, division, print_function,
                        unicode_literals)

import backtrader as bt

import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from framework import strategy, run_strategy_cli
from strategies.mean_reversion import (
    NAME, PARAMS, should_enter_long, should_exit_long,
)


@strategy(NAME, **PARAMS)
class MeanReversionStrategy(bt.Strategy):

    def log(self, txt, dt=None):
        dt = dt or self.datas[0].datetime.date(0)
        print('%s, %s' % (dt.isoformat(), txt))

    def __init__(self):
        self.dataclose = self.datas[0].close
        self.order = None
        self.buyprice = None
        self.buycomm = None

        self.bb = bt.indicators.BollingerBands(
            self.datas[0],
            period=self.params.bb_period,
            devfactor=self.params.bb_devfactor,
        )
        self.rsi = bt.indicators.RSI_Safe(
            self.datas[0], period=self.params.rsi_period,
        )
        # 仅启用趋势过滤时才创建 MA 指标，否则 backtrader 预热期会侵蚀早期信号
        self.trend_ma = bt.indicators.MovingAverageSimple(
            self.datas[0], period=self.params.trend_period,
        ) if self.params.trend_filter else None

    def notify_order(self, order):
        if order.status in [order.Submitted, order.Accepted]:
            return

        if order.status in [order.Completed]:
            if order.isbuy():
                self.log(
                    'BUY EXECUTED, Price: %.2f, Cost: %.2f, Comm %.2f' %
                    (order.executed.price,
                     order.executed.value,
                     order.executed.comm))
                self.buyprice = order.executed.price
                self.buycomm = order.executed.comm
            else:
                self.log('SELL EXECUTED, Price: %.2f, Cost: %.2f, Comm %.2f' %
                         (order.executed.price,
                          order.executed.value,
                          order.executed.comm))

        elif order.status in [order.Canceled, order.Margin, order.Rejected]:
            self.log('Order Canceled/Margin/Rejected')

        self.order = None

    def notify_trade(self, trade):
        if not trade.isclosed:
            return
        self.log('OPERATION PROFIT, GROSS %.2f, NET %.2f' %
                 (trade.pnl, trade.pnlcomm))

    def next(self):
        if self.order:
            return

        if not self.position:
            trend_ma_now = self.trend_ma[0] if self.trend_ma is not None else None
            if should_enter_long(
                self.dataclose[0], self.bb.lines.bot[0],
                self.rsi[0], self.params.rsi_oversold,
                trend_ma_now=trend_ma_now,
                trend_filter=self.params.trend_filter,
            ):
                ma_str = f', MA={trend_ma_now:.2f}' if trend_ma_now is not None else ''
                self.log('BUY CREATE, %.2f (BBlow=%.2f, RSI=%.1f%s)' % (
                    self.dataclose[0], self.bb.lines.bot[0], self.rsi[0], ma_str))
                self.order = self.buy()
        else:
            if should_exit_long(
                self.dataclose[0], self.bb.lines.mid[0],
                self.rsi[0], self.params.rsi_exit,
            ):
                self.log('SELL CREATE, %.2f (BBmid=%.2f, RSI=%.1f)' % (
                    self.dataclose[0], self.bb.lines.mid[0], self.rsi[0]))
                self.order = self.sell()


if __name__ == '__main__':
    run_strategy_cli(MeanReversionStrategy)
