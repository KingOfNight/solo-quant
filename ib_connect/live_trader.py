"""
实盘交易引擎
- 定期拉取最新价格 → 计算策略信号 → 通过 IB TWS API 下单
- 策略信号逻辑复用 em-backtrader/strategies/crude_oil.py 中的参数

运行方式：
    python ib_connect/live_trader.py --ticker USO --acct DU123456
"""
import argparse
import logging
import time
from collections import deque

from ib_connect.client import IBClient, make_contract
from ib_connect.config import add_ib_args, config_from_args, load_ib_config

logger = logging.getLogger(__name__)


def compute_ema(prices: list, period: int) -> float:
    """计算 EMA（指数移动平均）"""
    if len(prices) < period:
        return sum(prices) / len(prices)
    k = 2 / (period + 1)
    ema = prices[0]
    for p in prices[1:]:
        ema = p * k + ema * (1 - k)
    return ema


def compute_rsi(prices: list, period: int = 14) -> float:
    """计算 RSI"""
    if len(prices) < period + 1:
        return 50.0
    changes = [prices[i] - prices[i - 1] for i in range(1, len(prices))]
    gains = [max(c, 0) for c in changes[-period:]]
    losses = [abs(min(c, 0)) for c in changes[-period:]]
    avg_gain = sum(gains) / period
    avg_loss = sum(losses) / period
    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return 100 - (100 / (1 + rs))


class LiveTrader:
    def __init__(self, ticker: str, acct_id: str,
                 fast_period: int = 10, slow_period: int = 30,
                 rsi_period: int = 14, rsi_overbought: float = 70,
                 rsi_oversold: float = 30,
                 qty: int = 100, interval_sec: int = 60,
                 ib_host: str = None, ib_port: int = None,
                 ib_client_id: int = None):
        self.ticker = ticker
        self.acct_id = acct_id
        self.fast_period = fast_period
        self.slow_period = slow_period
        self.rsi_period = rsi_period
        self.rsi_overbought = rsi_overbought
        self.rsi_oversold = rsi_oversold
        self.qty = qty
        self.interval_sec = interval_sec

        cfg = load_ib_config(host=ib_host, port=ib_port, client_id=ib_client_id)
        logger.info('IB 连接配置：%s', cfg.describe())
        self.client = IBClient(cfg.host, cfg.port, cfg.client_id)
        self.contract = make_contract(ticker)
        self.prices = deque(maxlen=max(slow_period, rsi_period) + 5)
        self.position = 0  # 当前持仓数量（正数=多头）
        self.last_signal = None

    def _get_latest_price(self) -> float:
        data = self.client.get_market_data(self.contract)
        last = data.get('LAST', data.get('CLOSE'))
        if last is not None:
            return float(last)
        raise ValueError(f'无法获取 {self.ticker} 最新价格')

    def _compute_signal(self) -> str:
        """根据价格序列计算信号：'BUY'、'SELL' 或 None"""
        prices = list(self.prices)
        if len(prices) < self.slow_period:
            return None

        ema_fast = compute_ema(prices, self.fast_period)
        ema_fast_prev = compute_ema(prices[:-1], self.fast_period)
        ema_slow = compute_ema(prices, self.slow_period)
        ema_slow_prev = compute_ema(prices[:-1], self.slow_period)
        rsi = compute_rsi(prices, self.rsi_period)

        crossed_up = ema_fast_prev <= ema_slow_prev and ema_fast > ema_slow
        crossed_down = ema_fast_prev >= ema_slow_prev and ema_fast < ema_slow

        if crossed_up and rsi < self.rsi_overbought:
            return 'BUY'
        if crossed_down and rsi > self.rsi_oversold:
            return 'SELL'
        return None

    def run(self):
        if not self.client.start():
            logger.error('无法连接 IB Gateway，退出')
            return

        logger.info(f'实盘引擎启动 | 标的：{self.ticker} | 账户：{self.acct_id}')
        logger.info(f'策略参数：EMA({self.fast_period},{self.slow_period}) RSI({self.rsi_period}) | 间隔：{self.interval_sec}s')
        logger.info('预热数据中，等待足够价格样本...')

        while True:
            try:
                price = self._get_latest_price()
                self.prices.append(price)
                signal = self._compute_signal()

                logger.info(f'价格：{price:.2f} | EMA样本：{len(self.prices)}/{self.slow_period} | 信号：{signal or "持仓"}')

                if signal and signal != self.last_signal:
                    if signal == 'BUY' and self.position <= 0:
                        logger.info(f'>>> 买入信号，下市价单 {self.qty} 股')
                        order_id = self.client.place_order(self.contract, 'BUY', self.qty)
                        logger.info(f'订单已提交，orderId={order_id}')
                        self.position = self.qty
                        self.last_signal = 'BUY'

                    elif signal == 'SELL' and self.position > 0:
                        logger.info(f'>>> 卖出信号，下市价单 {self.position} 股')
                        order_id = self.client.place_order(self.contract, 'SELL', self.position)
                        logger.info(f'订单已提交，orderId={order_id}')
                        self.position = 0
                        self.last_signal = 'SELL'

            except KeyboardInterrupt:
                logger.info('用户中断，退出实盘引擎。')
                self.client.stop()
                break
            except Exception:
                logger.exception('运行异常')

            time.sleep(self.interval_sec)


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO,
                        format='%(asctime)s [%(levelname)s] %(name)s - %(message)s',
                        datefmt='%Y-%m-%d %H:%M:%S')
    parser = argparse.ArgumentParser(description='实盘交易引擎')
    parser.add_argument('--ticker', default='USO', help='股票代码')
    parser.add_argument('--acct', required=True, help='IB 账户 ID')
    parser.add_argument('--qty', type=int, default=100, help='每次交易数量（默认 100 股）')
    parser.add_argument('--fast', type=int, default=10)
    parser.add_argument('--slow', type=int, default=30)
    parser.add_argument('--interval', type=int, default=60, help='价格轮询间隔秒（默认 60）')
    add_ib_args(parser)
    args = parser.parse_args()

    cfg = config_from_args(args)

    trader = LiveTrader(
        ticker=args.ticker, acct_id=args.acct,
        fast_period=args.fast, slow_period=args.slow,
        qty=args.qty, interval_sec=args.interval,
        ib_host=cfg.host, ib_port=cfg.port, ib_client_id=cfg.client_id,
    )
    trader.run()
