import argparse
import bisect
import json as _json
import os
import sys

import backtrader as bt

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from framework import strategy, EquityCurveAnalyzer, TradeSignalAnalyzer
from strategies.orb_intraday import (
    NAME, PARAMS,
    to_et, is_in_opening_range, is_after_or, is_eod,
    passes_long_filter, passes_short_filter,
    position_size_for_stop,
)


@strategy(NAME, **PARAMS)
class OrbIntradayStrategy(bt.Strategy):

    def log(self, txt, dt=None):
        dt = dt or self.datas[0].datetime.datetime(0)
        print(f'{dt.isoformat()}, {txt}')

    def __init__(self):
        self.dataclose = self.datas[0].close
        self.datahigh = self.datas[0].high
        self.datalow = self.datas[0].low
        self.order = None

        self._cur_et_date = None
        self._or_high = None
        self._or_low = None

        project_root = os.path.dirname(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        )
        if project_root not in sys.path:
            sys.path.insert(0, project_root)
        from crawler.db.database import query_market_sentiment
        df_fg = query_market_sentiment('CNN_FEAR_GREED')
        if df_fg is None or df_fg.empty:
            self._fg_by_date = {}
            self._fg_dates = []
        else:
            self._fg_by_date = {
                idx.date().isoformat(): float(row['value'])
                for idx, row in df_fg.iterrows()
            }
            self._fg_dates = sorted(self._fg_by_date.keys())

    def _fg_prev_day(self, date_str: str):
        """返回严格早于 date_str 的最近 F&G 值（避免未来函数）。"""
        if not self._fg_dates:
            return None
        idx = bisect.bisect_left(self._fg_dates, date_str)
        if idx == 0:
            return None
        return self._fg_by_date[self._fg_dates[idx - 1]]

    def notify_order(self, order):
        if order.status in [order.Submitted, order.Accepted]:
            return
        if order.status == order.Completed:
            side = 'BUY' if order.isbuy() else 'SELL'
            self.log(f'{side} EXECUTED, Price: {order.executed.price:.2f}, '
                     f'Cost: {order.executed.value:.2f}, Comm: {order.executed.comm:.2f}')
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

        bar_dt = self.datas[0].datetime.datetime(0)
        et_dt = to_et(bar_dt)
        et_t = et_dt.time()
        et_date = et_dt.date().isoformat()

        if et_date != self._cur_et_date:
            self._cur_et_date = et_date
            self._or_high = None
            self._or_low = None

        if is_in_opening_range(et_t, self.params.or_minutes):
            h, l = self.datahigh[0], self.datalow[0]
            self._or_high = h if self._or_high is None else max(self._or_high, h)
            self._or_low = l if self._or_low is None else min(self._or_low, l)
            return

        if is_eod(et_t, self.params.eod_buffer_min):
            if self.position:
                self.log(f'EOD CLOSE, {self.dataclose[0]:.2f}')
                self.order = self.close()
            return

        if not is_after_or(et_t, self.params.or_minutes):
            return

        if self._or_high is None or self._or_low is None:
            return

        close_now = self.dataclose[0]
        fg = self._fg_prev_day(et_date)

        if not self.position:
            if (close_now > self._or_high and
                    passes_long_filter(fg, self.params.fg_long_threshold,
                                       self.params.use_fg_filter)):
                stop_dist = max(close_now - self._or_low, 1e-6)
                shares = position_size_for_stop(
                    equity=self.broker.getvalue(),
                    stop_distance=stop_dist,
                    close=close_now,
                    risk_pct=self.params.risk_pct,
                )
                if shares > 0:
                    self.log(f'BUY CREATE, {close_now:.2f}, '
                             f'OR=[{self._or_low:.2f},{self._or_high:.2f}], '
                             f'FG={fg}, size={shares}')
                    self.order = self.buy(size=shares)
            elif (self.params.allow_short and close_now < self._or_low and
                  passes_short_filter(fg, self.params.fg_short_threshold,
                                       self.params.use_fg_filter)):
                stop_dist = max(self._or_high - close_now, 1e-6)
                shares = position_size_for_stop(
                    equity=self.broker.getvalue(),
                    stop_distance=stop_dist,
                    close=close_now,
                    risk_pct=self.params.risk_pct,
                )
                if shares > 0:
                    self.log(f'SHORT CREATE, {close_now:.2f}, '
                             f'OR=[{self._or_low:.2f},{self._or_high:.2f}], '
                             f'FG={fg}, size={shares}')
                    self.order = self.sell(size=shares)
        else:
            if self.position.size > 0 and self.datalow[0] <= self._or_low:
                self.log(f'STOP LONG, {close_now:.2f}, OR_low={self._or_low:.2f}')
                self.order = self.close()
            elif self.position.size < 0 and self.datahigh[0] >= self._or_high:
                self.log(f'STOP SHORT, {close_now:.2f}, OR_high={self._or_high:.2f}')
                self.order = self.close()


def main():
    schema = OrbIntradayStrategy.__param_schema__

    parser = argparse.ArgumentParser(description=f'{NAME} 回测')
    parser.add_argument('--ticker', default='SPY')
    parser.add_argument('--interval', default='5m',
                        choices=['1m', '5m', '15m', '30m', '1h'])
    parser.add_argument('--cash', type=float, default=100000.0)
    parser.add_argument('--commission', type=float, default=0.001)
    parser.add_argument('--fromdate', default='2026-02-17')
    parser.add_argument('--todate', default='2026-04-28')
    parser.add_argument('--plot', type=lambda x: x.lower() != 'false', default=False)

    type_map = {'int': int, 'float': float,
                'bool': lambda x: x.lower() in ('true', '1', 'yes')}
    for p in schema:
        parser.add_argument(f'--{p["arg"]}',
                            type=type_map.get(p['type'], float),
                            default=p['default'])

    args = parser.parse_args()

    project_root = os.path.dirname(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    )
    if project_root not in sys.path:
        sys.path.insert(0, project_root)
    from crawler.db.database import query_prices

    df = query_prices(args.ticker,
                      start=args.fromdate,
                      end=args.todate + ' 23:59:59',
                      interval=args.interval)
    if df is None or df.empty:
        print(f'数据库无 {args.ticker} 在 {args.fromdate} ~ {args.todate} 区间的 {args.interval} 数据')
        sys.exit(1)

    minutes_map = {'1m': 1, '5m': 5, '15m': 15, '30m': 30, '1h': 60}
    compression = minutes_map[args.interval]

    cerebro = bt.Cerebro()
    data = bt.feeds.PandasData(
        dataname=df,
        timeframe=bt.TimeFrame.Minutes,
        compression=compression,
    )
    cerebro.adddata(data)

    strat_kwargs = {p['arg']: getattr(args, p['arg']) for p in schema}
    cerebro.addstrategy(OrbIntradayStrategy, **strat_kwargs)
    cerebro.broker.setcash(args.cash)
    cerebro.broker.setcommission(commission=args.commission)
    cerebro.addanalyzer(bt.analyzers.SharpeRatio, _name='sharpe',
                        timeframe=bt.TimeFrame.Days, annualize=True)
    cerebro.addanalyzer(bt.analyzers.DrawDown, _name='drawdown')
    cerebro.addanalyzer(bt.analyzers.TradeAnalyzer, _name='trades')
    cerebro.addanalyzer(EquityCurveAnalyzer, _name='equity')
    cerebro.addanalyzer(TradeSignalAnalyzer, _name='trade_signals')

    initial_cash = cerebro.broker.getvalue()
    param_str = ', '.join(f'{p["arg"]}={strat_kwargs[p["arg"]]}' for p in schema)
    print(f'回测标的：{args.ticker}  |  粒度：{args.interval}  |  区间：{args.fromdate} ~ {args.todate}')
    print(f'策略参数：{NAME}({param_str})  |  初始资金：${args.cash:,.0f}  |  手续费：{args.commission*100:.1f}%')
    print('运行回测中...\n')

    results = cerebro.run()

    final_value = cerebro.broker.getvalue()
    print('\n' + '=' * 50)
    print('            回测绩效报告')
    print('=' * 50)
    print(f'  起始资金      : $ {initial_cash:,.2f}')
    print(f'  最终资金      : $ {final_value:,.2f}')
    total_return = (final_value - initial_cash) / initial_cash * 100
    print(f'  总收益率      : {total_return:.2f} %')
    sharpe = results[0].analyzers.sharpe.get_analysis().get('sharperatio', None)
    print(f'  年化夏普比率  : {f"{sharpe:.4f}" if sharpe is not None else "N/A"}')
    dd = results[0].analyzers.drawdown.get_analysis()
    print(f'  最大回撤      : {dd.get("max", {}).get("drawdown", 0):.2f} %')
    ta = results[0].analyzers.trades.get_analysis()
    print(f'  总交易次数    : {ta.get("total", {}).get("closed", 0)}')
    print(f'  盈利交易次数  : {ta.get("won", {}).get("total", 0)}')
    print(f'  亏损交易次数  : {ta.get("lost", {}).get("total", 0)}')
    print('=' * 50)

    equity_data = results[0].analyzers.equity.get_analysis().get('equity_curve', [])
    if equity_data:
        print(f'EQUITY_JSON:{_json.dumps(equity_data, ensure_ascii=False)}')
    trades_data = results[0].analyzers.trade_signals.get_analysis().get('trades', [])
    print(f'TRADES_JSON:{_json.dumps(trades_data, ensure_ascii=False)}')

    if args.plot:
        cerebro.plot(style='candle', barup='red', bardown='green')


if __name__ == '__main__':
    main()
