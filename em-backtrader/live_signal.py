"""从任意 backtrader 策略提取「最新一根 bar 上的下单意图」。

**为什么不逐个策略手写信号函数**：scripts/next_day_signal_bt.py 是给均值回归
专门写的——把 BB/RSI 的阈值判断又实现了一遍。那种做法每加一个策略就要重写一次，
而且**回测与信号两套代码会悄悄漂移**（改了策略却忘了改信号，信号仍按旧逻辑推送，
不会报错）。

这里改为：把策略原样喂进 cerebro 跑完整历史，捕获它在**最后一根 bar** 上真正
提交的订单。信号即回测行为本身，不存在两套实现，也就没有漂移的可能。

代价是每次要重跑一遍历史（实测单标的数千根 bar 约 0.2s），完全可接受。
"""
import datetime
from typing import Any, Dict, Optional

import backtrader as bt


class _OrderIntentAnalyzer(bt.Analyzer):
    """记录每次订单提交时所处的 bar 日期与方向/数量。

    只认 Submitted：那是策略**做出决定**的时刻。若等到 Completed，成交发生在
    次一 bar，日期会晚一天，最后一根 bar 的决定反而永远捕获不到。
    """

    def start(self):
        self.intents = []

    def notify_order(self, order):
        if order.status != order.Submitted:
            return
        self.intents.append({
            'date': self.strategy.data.datetime.date(0),
            'action': 'BUY' if order.isbuy() else 'SELL',
            'size': abs(int(order.created.size)),
            'price': float(self.strategy.data.close[0]),
        })

    def get_analysis(self):
        return {'intents': self.intents}


def extract_signal(strategy_cls, df, ticker: str, params: Dict[str, Any],
                   cash: float = 100_000.0,
                   commission: float = 0.001) -> Optional[Dict[str, Any]]:
    """跑一遍策略，返回它在最新 bar 上的下单意图；无意图则返回 None。

    返回 {date, action, size, price, position} —— position 为跑完后的持仓股数，
    供调用方核对（例如卖出意图不应超过实际持仓）。

    df 需为 crawler.db.database.query_prices 的输出（DatetimeIndex + OHLCV）。
    """
    if df is None or df.empty or len(df) < 2:
        return None

    cerebro = bt.Cerebro(stdstats=False)
    data = bt.feeds.PandasData(
        dataname=df,
        # 与 framework.run_strategy_cli 一致：把标的代码带进 feed，
        # 依赖分红/交易规则的策略（如股息择仓）需要它
        name=ticker,
        fromdate=df.index[0].to_pydatetime(),
        todate=df.index[-1].to_pydatetime() + datetime.timedelta(days=1),
    )
    cerebro.adddata(data)
    cerebro.addstrategy(strategy_cls, **params)
    cerebro.broker.setcash(cash)
    cerebro.broker.setcommission(commission=commission)
    cerebro.addanalyzer(_OrderIntentAnalyzer, _name='intent')

    import contextlib
    import io
    # 策略的 log() 直接 print，会污染调用方的 stdout（信号任务的日志、API 响应）
    with contextlib.redirect_stdout(io.StringIO()):
        results = cerebro.run()

    strat = results[0]
    intents = strat.analyzers.intent.get_analysis()['intents']
    if not intents:
        return None

    last_bar = df.index[-1].date()
    last = intents[-1]
    if last['date'] != last_bar:
        return None                       # 最新 bar 上没有新决定 → 今日无信号

    return {
        'date': last_bar.isoformat(),
        'action': last['action'],
        'size': last['size'],
        'price': last['price'],
        'position': int(strat.position.size),
    }
