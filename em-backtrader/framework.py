"""策略框架：Param 描述符、@strategy 装饰器、自动 CLI 入口。"""

import argparse
import datetime
import os
import re
import sys
from typing import Any, Dict, List, Optional, Type

import backtrader as bt


class EquityCurveAnalyzer(bt.Analyzer):
    """记录每日收盘时的组合净值，用于绘制收益曲线。"""

    def start(self):
        self._equity = []

    def next(self):
        dt = self.strategy.datas[0].datetime.date(0).isoformat()
        value = self.strategy.broker.getvalue()
        self._equity.append({'date': dt, 'value': round(value, 2)})

    def get_analysis(self):
        return {'equity_curve': self._equity}


class TradeSignalAnalyzer(bt.Analyzer):
    """记录每笔已完结交易的买卖信号，用于图表标注。"""

    def start(self):
        self._trades = []

    def notify_trade(self, trade):
        if not trade.isclosed:
            return
        entry_date = bt.num2date(trade.dtopen).date().isoformat()
        exit_date = bt.num2date(trade.dtclose).date().isoformat()
        if trade.history:
            direction = 'long' if trade.history[0].event.size > 0 else 'short'
            exit_price = round(trade.history[-1].event.price, 4)
            # 数量取各次开仓成交之和：分批建仓时只取首笔会少报
            qty = abs(sum(e.event.size for e in trade.history
                          if (e.event.size > 0) == (trade.history[0].event.size > 0)))
        else:
            # 没有成交明细时**不猜**：已平仓 trade 的 size 恒为 0、price 是开仓均价，
            # 拿它们充数会在图上显示「买入 0 股」和相同的买卖价，比缺失更糟。
            direction = 'long'
            exit_price = None
            qty = None
        self._trades.append({
            'entry_date': entry_date,
            'entry_price': round(trade.price, 4),
            'exit_date': exit_date,
            'exit_price': exit_price,
            'qty': qty,
            'direction': direction,
            'pnl': round(trade.pnlcomm, 2),
        })

    def get_analysis(self):
        return {'trades': self._trades}


class Param:
    """策略可调参数描述，提供 UI 元数据和默认值。"""

    def __init__(self, type: type = float, *, default: Any, min: Optional[float] = None,
                 max: Optional[float] = None, step: Optional[float] = None,
                 label: str = '', wf_sweep: bool = True):
        self.type = type
        self.default = default
        self.min = min
        self.max = max
        self.step = step
        self.label = label
        # 是否参与 walk-forward 默认网格扫描。min/max 只决定 UI 呈现（滑杆）；
        # 资金配置量等"非 edge"参数应设 wf_sweep=False，避免污染稳健性判定。
        self.wf_sweep = wf_sweep

    def to_meta(self, name: str) -> dict:
        type_name = {int: 'int', float: 'float', bool: 'bool'}.get(self.type, 'float')
        ui_type = 'switch' if self.type is bool else ('slider' if self.min is not None and self.max is not None else 'number_input')
        meta = {
            'arg': name,
            'type': type_name,
            'ui_type': ui_type,
            'default': self.default,
            'label': self.label or name,
        }
        if self.min is not None:
            meta['min'] = self.min
        if self.max is not None:
            meta['max'] = self.max
        if self.step is not None:
            meta['step'] = self.step
        if not self.wf_sweep:
            meta['wf_sweep'] = False
        return meta


def _camel_to_kebab(name: str) -> str:
    s1 = re.sub(r'([A-Z]+)([A-Z][a-z])', r'\1-\2', name)
    return re.sub(r'([a-z0-9])([A-Z])', r'\1-\2', s1).lower()


def strategy(name: str, **params):
    """装饰器：标记策略类，注入 backtrader params 和 UI 元数据。

    Usage:
        @strategy("双EMA+RSI",
            fast_period=Param(int, default=10, min=5, max=30, label="快线 EMA 周期"),
            slow_period=Param(int, default=30, min=10, max=60, label="慢线 EMA 周期"),
        )
        class MyStrategy(bt.Strategy):
            def __init__(self):
                self.ema = bt.indicators.EMA(self.datas[0], period=self.params.fast_period)
    """

    bt_params = tuple((k, p.default) for k, p in params.items())
    param_schema = [p.to_meta(k) for k, p in params.items()]

    def decorator(cls: Type[bt.Strategy]) -> Type[bt.Strategy]:
        # 通过创建子类注入 params，利用 backtrader 的 metaclass 自动处理
        metacls = type(cls)
        new_cls = metacls(cls.__name__, (cls,), {'params': bt_params})
        new_cls.__module__ = cls.__module__
        new_cls.__qualname__ = cls.__qualname__

        # 设置元数据
        new_cls.__strategy_name__ = name
        new_cls.__strategy_id__ = _camel_to_kebab(cls.__name__)
        new_cls.__param_schema__ = param_schema

        return new_cls

    return decorator


def _print_results(cerebro, results, initial_cash):
    """标准化绩效报告输出。"""
    import json as _json

    strat = results[0]
    final_value = cerebro.broker.getvalue()

    print('\n' + '=' * 50)
    print('            回测绩效报告')
    print('=' * 50)
    print(f'  起始资金      : $ {initial_cash:,.2f}')
    print(f'  最终资金      : $ {final_value:,.2f}')

    total_return = (final_value - initial_cash) / initial_cash * 100
    print(f'  总收益率      : {total_return:.2f} %')

    sharpe = strat.analyzers.sharpe.get_analysis().get('sharperatio', None)
    print(f'  年化夏普比率  : {f"{sharpe:.4f}" if sharpe is not None else "N/A"}')

    dd = strat.analyzers.drawdown.get_analysis()
    print(f'  最大回撤      : {dd.get("max", {}).get("drawdown", 0):.2f} %')

    ta = strat.analyzers.trades.get_analysis()
    print(f'  总交易次数    : {ta.get("total", {}).get("closed", 0)}')
    print(f'  盈利交易次数  : {ta.get("won", {}).get("total", 0)}')
    print(f'  亏损交易次数  : {ta.get("lost", {}).get("total", 0)}')
    print('=' * 50)

    # 输出逐日净值 JSON
    equity_data = strat.analyzers.equity.get_analysis().get('equity_curve', [])
    if equity_data:
        print(f'EQUITY_JSON:{_json.dumps(equity_data, ensure_ascii=False)}')

    # 输出交易信号 JSON
    trades_data = strat.analyzers.trade_signals.get_analysis().get('trades', [])
    print(f'TRADES_JSON:{_json.dumps(trades_data, ensure_ascii=False)}')


def run_strategy_cli(strategy_cls: Type[bt.Strategy]):
    """自动生成 CLI 入口并执行回测。策略文件的 __main__ 块只需调用此函数。"""
    schema = getattr(strategy_cls, '__param_schema__', [])
    strategy_name = getattr(strategy_cls, '__strategy_name__', strategy_cls.__name__)

    parser = argparse.ArgumentParser(description=f'{strategy_name} 回测')
    parser.add_argument('--ticker', default='USO')
    parser.add_argument('--cash', type=float, default=100000.0)
    parser.add_argument('--commission', type=float, default=0.001)
    parser.add_argument('--fromdate', default='2006-01-01')
    parser.add_argument('--todate', default='2024-12-31')
    parser.add_argument('--plot', type=lambda x: x.lower() != 'false', default=True)

    type_map = {'int': int, 'float': float, 'bool': lambda x: x.lower() in ('true', '1', 'yes')}
    for p in schema:
        arg_name = f'--{p["arg"]}'
        parser.add_argument(arg_name, type=type_map.get(p['type'], float), default=p['default'])

    args = parser.parse_args()

    project_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(
        sys.modules[strategy_cls.__module__].__file__
    ))))
    if project_root not in sys.path:
        sys.path.insert(0, project_root)
    from crawler.db.database import query_prices

    df = query_prices(args.ticker, start=args.fromdate, end=args.todate, interval='1d')
    if df is None or df.empty:
        print(f'数据库无 {args.ticker} 在 {args.fromdate} ~ {args.todate} 区间的数据，请先运行 crawler 调度器')
        sys.exit(1)

    # 构建策略参数
    strat_kwargs = {}
    for p in schema:
        strat_kwargs[p['arg']] = getattr(args, p['arg'])

    # tradehistory=True 才会填充 trade.history。不开的话 TradeSignalAnalyzer 只能
    # 退到 trade.size / trade.price，而已平仓的 trade 其 size 恒为 0、price 是
    # 开仓均价——图上就会显示「买入 0 股」且买卖价相同。
    cerebro = bt.Cerebro(tradehistory=True)
    data = bt.feeds.PandasData(
        dataname=df,
        # 把标的代码带进 feed（策略内可用 self.data._name 读到）。分红、印花税等
        # 与标的绑定的规则需要它，否则策略只能看到一串匿名 OHLCV。
        name=args.ticker,
        fromdate=datetime.datetime.strptime(args.fromdate, '%Y-%m-%d'),
        todate=datetime.datetime.strptime(args.todate, '%Y-%m-%d'),
    )
    cerebro.adddata(data)
    cerebro.addstrategy(strategy_cls, **strat_kwargs)
    cerebro.broker.setcash(args.cash)
    cerebro.broker.setcommission(commission=args.commission)
    cerebro.addsizer(bt.sizers.PercentSizer, percents=95)
    cerebro.addanalyzer(bt.analyzers.SharpeRatio, _name='sharpe',
                        timeframe=bt.TimeFrame.Days, annualize=True)
    cerebro.addanalyzer(bt.analyzers.DrawDown, _name='drawdown')
    cerebro.addanalyzer(bt.analyzers.Returns, _name='returns')
    cerebro.addanalyzer(bt.analyzers.TradeAnalyzer, _name='trades')
    cerebro.addanalyzer(EquityCurveAnalyzer, _name='equity')
    cerebro.addanalyzer(TradeSignalAnalyzer, _name='trade_signals')

    param_str = ', '.join(f'{p["arg"]}={strat_kwargs[p["arg"]]}' for p in schema)
    print(f'回测标的：{args.ticker}  |  区间：{args.fromdate} ~ {args.todate}')
    print(f'策略参数：{strategy_name}({param_str})  |  初始资金：${args.cash:,.0f}  |  手续费：{args.commission*100:.1f}%')
    print('运行回测中...\n')

    initial_cash = cerebro.broker.getvalue()
    results = cerebro.run()
    _print_results(cerebro, results, initial_cash)

    if args.plot:
        cerebro.plot(style='candle', barup='red', bardown='green')
