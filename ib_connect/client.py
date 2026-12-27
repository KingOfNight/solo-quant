"""
IB TWS API 客户端
通过官方 ibapi 库连接 TWS 或 IB Gateway（socket 协议）
端口：7497（TWS Paper）/ 7496（TWS Live）/ 4002（IB Gateway Paper）
连接参数由 ib_connect/config.py 统一管理，详见该模块文档

核心工具：
- IB_INTERVAL_SPEC: 统一的 interval → (bar_size, chunk_duration, min_history_default) 映射。
- IBClient.get_historical_bars(...): 单段历史 K 线（供实盘 / 持仓快照使用）。
- IBClient.get_historical_bars_range(contract, interval, start, end): 按范围自动分段
  拉取、去重、合并；段间 sleep 避免 pacing violation，对错误 165 做指数退避重试。
"""
import datetime
import logging
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd
from ibapi.client import EClient
from ibapi.contract import Contract
from ibapi.wrapper import EWrapper
from ibapi.order import Order

logger = logging.getLogger(__name__)

# interval → (bar_size, 单次 chunk 最大 duration, 默认最早回溯日期)
# chunk_duration 对 IB 官方上限留余量：
#   1 day → 30Y，取 5Y 足够
#   1 hour → 1M（上限 1M）
#   30/15/5 mins → 2W（上限 2W）
#   1 min → 1D（上限 1D，当日）
IB_INTERVAL_SPEC: Dict[str, Tuple[str, str, Optional[str]]] = {
    '1d':  ('1 day',   '5 Y',  '2006-01-01'),
    '1h':  ('1 hour',  '1 M',  None),
    '30m': ('30 mins', '2 W',  None),
    '15m': ('15 mins', '2 W',  None),
    '5m':  ('5 mins',  '2 W',  None),
    '1m':  ('1 min',   '1 D',  None),
}

# 向后兼容别名（派生自 IB_INTERVAL_SPEC，保持原有 import 不破坏）
BAR_SIZE_MAP = {k: v[0] for k, v in IB_INTERVAL_SPEC.items()}
DURATION_MAP = {k: v[1] for k, v in IB_INTERVAL_SPEC.items()}

# pacing 错误码：162 数据服务错误 / 165 pacing violation / 366 无历史数据
_PACING_ERROR_CODES = {162, 165}
_NO_DATA_ERROR_CODES = {366}


def _parse_duration_days(duration: str) -> int:
    """把 IB duration 字符串（'5 Y'/'1 M'/'2 W'/'1 D'）转换成近似天数，用于 _plan_chunks 游走。"""
    n, unit = duration.strip().split()
    n = int(n)
    unit = unit.upper()
    if unit == 'Y':
        return n * 365
    if unit == 'M':
        return n * 30
    if unit == 'W':
        return n * 7
    if unit == 'D':
        return n
    if unit == 'S':
        return max(1, n // 86400)
    raise ValueError(f'无法解析的 duration: {duration}')


def _fmt_end_datetime(dt: datetime.datetime) -> str:
    """IB 的 endDateTime 需要 'YYYYMMDD HH:MM:SS' 或空字符串（=当前）。"""
    return dt.strftime('%Y%m%d %H:%M:%S')


def _plan_chunks(interval: str,
                 start: Optional[str],
                 end: Optional[str]) -> List[Tuple[str, str]]:
    """把 [start, end] 区间切成 IB 可接受的段，返回 [(endDateTime, duration), ...]，顺序从新到旧。

    - start/end 是 'YYYY-MM-DD' 字符串或 None
    - start=None → 使用 IB_INTERVAL_SPEC[interval][2]（日线 '2006-01-01'，其他粒度单段即可）
    - end=None → 以当前时间为锚点，endDateTime 传空字符串给 IB
    """
    spec = IB_INTERVAL_SPEC[interval]
    _, chunk_duration, min_history = spec
    chunk_days = _parse_duration_days(chunk_duration)

    now = datetime.datetime.now()
    if end is None:
        anchor = now
        first_end_str = ''  # IB 约定：空串表示 "now"
    else:
        anchor = datetime.datetime.strptime(end, '%Y-%m-%d').replace(hour=23, minute=59, second=59)
        first_end_str = _fmt_end_datetime(anchor)

    if start is None:
        if min_history:
            start_dt = datetime.datetime.strptime(min_history, '%Y-%m-%d')
        else:
            # 无默认回溯 → 单段即可
            return [(first_end_str, chunk_duration)]
    else:
        start_dt = datetime.datetime.strptime(start, '%Y-%m-%d')

    chunks: List[Tuple[str, str]] = []
    cursor_end = anchor
    end_str = first_end_str
    while True:
        chunks.append((end_str, chunk_duration))
        next_end = cursor_end - datetime.timedelta(days=chunk_days)
        if next_end <= start_dt:
            break
        cursor_end = next_end
        end_str = _fmt_end_datetime(cursor_end)
    return chunks


class IBClient(EWrapper, EClient):
    """基于官方 ibapi 的 IB 客户端，后台线程运行消息循环，对外暴露同步方法。"""

    def __init__(self, host: str = '127.0.0.1', port: int = 7496, client_id: int = 1):
        EClient.__init__(self, self)
        self.host = host
        self.port = port
        self.client_id = client_id

        self.next_order_id: Optional[int] = None
        self._connect_event = threading.Event()
        self._thread: Optional[threading.Thread] = None

        # 数据收集缓冲区（由 EWrapper 回调写入，查询方法读取）
        self._req_id = 0
        self._lock = threading.Lock()

        # 账户
        self._accounts: List[str] = []
        self._account_event = threading.Event()

        # 账户摘要
        self._account_summary: Dict[str, Any] = {}
        self._summary_event = threading.Event()

        # 持仓
        self._positions: List[Dict] = []
        self._positions_event = threading.Event()

        # 合约详情
        self._contract_details: List[Dict] = []
        self._contract_event = threading.Event()

        # 行情快照
        self._market_data: Dict[str, Any] = {}
        self._market_event = threading.Event()

        # 历史数据
        self._historical_bars: List[Dict] = []
        self._historical_event = threading.Event()
        # 当前活跃的历史数据 reqId；回调据此过滤陈旧请求，避免跨 ticker 数据污染
        self._active_hist_req_id: Optional[int] = None

        # 订单
        self._open_orders: List[Dict] = []
        self._orders_event = threading.Event()
        self._order_id_event = threading.Event()

        # 成交记录
        self._executions: List[Dict] = []
        self._executions_event = threading.Event()

        # 每个活动 reqId 的错误状态槽（供 get_historical_bars_range 判定是否重试）
        self._req_errors: Dict[int, Tuple[int, str]] = {}

        # 期权链
        self._opt_params: List[Dict] = []
        self._opt_params_event = threading.Event()
        # 期权 Greeks/IV：reqId → {tickType: {impliedVol, delta, optPrice}}
        self._opt_compute: Dict[int, Dict[int, Dict]] = {}

    def _next_req_id(self) -> int:
        with self._lock:
            self._req_id += 1
            return self._req_id

    # ── 连接管理 ──────────────────────────────────────────

    def start(self) -> bool:
        """建立连接并启动后台消息线程，等待 nextValidId 确认连接就绪。"""
        self._connect_event.clear()
        try:
            self.connect(self.host, self.port, self.client_id)
        except Exception as e:
            logger.error('连接 IB Gateway 失败：%s', e)
            return False

        self._thread = threading.Thread(target=self.run, daemon=True)
        self._thread.start()

        if not self._connect_event.wait(timeout=10):
            logger.error('连接超时：未收到 nextValidId 回调')
            self.disconnect()
            return False

        logger.info('已连接 IB Gateway（%s:%d, clientId=%d）', self.host, self.port, self.client_id)
        # 默认使用延迟行情（3=DELAYED, 4=DELAYED_FROZEN），免订阅可用
        self.reqMarketDataType(3)
        return True

    def stop(self):
        """断开连接。"""
        if self.isConnected():
            self.disconnect()
            logger.info('已断开 IB Gateway 连接')

    # ── EWrapper 回调：连接 ────────────────────────────────

    def nextValidId(self, orderId: int):
        self.next_order_id = orderId
        self._connect_event.set()

    def error(self, reqId, errorCode, errorString, advancedOrderRejectJson=''):
        if errorCode in (2104, 2106, 2158):  # 正常连接通知
            logger.debug('IB 通知 [%d]: %s', errorCode, errorString)
            return
        logger.warning('IB 错误 [reqId=%d, code=%d]: %s', reqId, errorCode, errorString)
        # 数据相关错误（pacing / 无历史权限 / 无数据）记入状态槽，
        # 并触发 historical_event 解锁等待中的调用方。
        if reqId >= 0 and errorCode in _PACING_ERROR_CODES | _NO_DATA_ERROR_CODES | {200, 162, 165, 366}:
            self._req_errors[reqId] = (errorCode, errorString)
            # 仅当错误属于当前活跃历史请求时解锁，避免陈旧错误打断新请求
            if reqId == self._active_hist_req_id:
                self._historical_event.set()

    # ── EWrapper 回调：账户 ────────────────────────────────

    def managedAccounts(self, accountsList: str):
        self._accounts = [a.strip() for a in accountsList.split(',') if a.strip()]
        self._account_event.set()

    def accountSummary(self, reqId, account, tag, value, currency):
        self._account_summary[tag] = {'value': value, 'currency': currency}

    def accountSummaryEnd(self, reqId):
        self._summary_event.set()

    def position(self, account, contract, pos, avgCost):
        self._positions.append({
            'account': account,
            'symbol': contract.symbol,
            'secType': contract.secType,
            'exchange': contract.exchange,
            'conId': contract.conId,
            'position': pos,
            'avgCost': avgCost,
        })

    def positionEnd(self):
        self._positions_event.set()

    # ── EWrapper 回调：合约 ────────────────────────────────

    def contractDetails(self, reqId, contractDetails):
        c = contractDetails.contract
        self._contract_details.append({
            'conId': c.conId,
            'symbol': c.symbol,
            'secType': c.secType,
            'exchange': c.exchange,
            'currency': c.currency,
            'localSymbol': c.localSymbol,
        })

    def contractDetailsEnd(self, reqId):
        self._contract_event.set()

    # ── EWrapper 回调：行情 ────────────────────────────────

    def tickPrice(self, reqId, tickType, price, attrib):
        from ibapi.ticktype import TickTypeEnum
        name = TickTypeEnum.to_str(tickType)
        self._market_data[name] = price

    def tickSize(self, reqId, tickType, size):
        from ibapi.ticktype import TickTypeEnum
        name = TickTypeEnum.to_str(tickType)
        self._market_data[name] = size

    def tickSnapshotEnd(self, reqId):
        self._market_event.set()

    # ── EWrapper 回调：历史数据 ────────────────────────────

    def historicalData(self, reqId, bar):
        if reqId != self._active_hist_req_id:
            return
        self._historical_bars.append({
            'date': bar.date,
            'open': bar.open,
            'high': bar.high,
            'low': bar.low,
            'close': bar.close,
            'volume': bar.volume,
        })

    def historicalDataEnd(self, reqId, start, end):
        if reqId != self._active_hist_req_id:
            return
        self._historical_event.set()

    # ── EWrapper 回调：订单 ────────────────────────────────

    def openOrder(self, orderId, contract, order, orderState):
        self._open_orders.append({
            'orderId': orderId,
            'symbol': contract.symbol,
            'action': order.action,
            'totalQuantity': order.totalQuantity,
            'orderType': order.orderType,
            'lmtPrice': order.lmtPrice,
            'status': orderState.status,
        })

    def openOrderEnd(self):
        self._orders_event.set()

    def orderStatus(self, orderId, status, filled, remaining,
                    avgFillPrice, permId, parentId, lastFillPrice,
                    clientId, whyHeld, mktCapPrice=0.0):
        logger.info('订单状态 [%d]: %s, filled=%s, remaining=%s', orderId, status, filled, remaining)

    # ── EWrapper 回调：成交 ────────────────────────────────

    def execDetails(self, reqId, contract, execution):
        record = {
            'execId': execution.execId,
            'orderId': execution.orderId,
            'symbol': contract.symbol,
            'secType': contract.secType,
            'exchange': execution.exchange,
            'side': execution.side,  # BOT/SLD
            'shares': float(execution.shares),
            'price': float(execution.price),
            'time': execution.time,  # 'YYYYMMDD HH:MM:SS zone'
            'account': execution.acctNumber,
            'cumQty': float(execution.cumQty),
            'avgPrice': float(execution.avgPrice),
        }
        self._executions.append(record)
        try:
            from utils.notifier import send_async, format_fill, is_configured
            if is_configured():
                send_async(format_fill(
                    symbol=record['symbol'],
                    side=record['side'],
                    shares=record['shares'],
                    price=record['price'],
                    time_str=record['time'],
                    account=record['account'],
                ))
        except Exception:
            logger.exception('Telegram 通知发送失败（已忽略）')

    def execDetailsEnd(self, reqId):
        self._executions_event.set()

    # ── EWrapper 回调：期权链 / Greeks ─────────────────────

    def securityDefinitionOptionParameter(self, reqId, exchange, underlyingConId,
                                          tradingClass, multiplier, expirations, strikes):
        self._opt_params.append({
            'exchange': exchange,
            'underlyingConId': underlyingConId,
            'tradingClass': tradingClass,
            'multiplier': multiplier,
            'expirations': sorted(expirations),
            'strikes': sorted(strikes),
        })

    def securityDefinitionOptionParameterEnd(self, reqId):
        self._opt_params_event.set()

    def tickOptionComputation(self, reqId, tickType, tickAttrib, impliedVol, delta,
                              optPrice, pvDividend, gamma, vega, theta, undPrice):
        self._opt_compute.setdefault(reqId, {})[tickType] = {
            'impliedVol': impliedVol if impliedVol and impliedVol > 0 else None,
            'delta': delta if delta is not None and -2 < delta < 2 else None,
            'optPrice': optPrice if optPrice and optPrice > 0 else None,
            'gamma': gamma,
            'vega': vega,
            'theta': theta,
            'undPrice': undPrice if undPrice and undPrice > 0 else None,
        }

    # ── 公开方法：账户 ────────────────────────────────────

    def get_accounts(self, timeout: float = 10) -> List[str]:
        """获取账户列表。"""
        self._account_event.clear()
        self._accounts = []
        self.reqManagedAccts()
        if not self._account_event.wait(timeout=timeout):
            logger.warning('获取账户列表超时')
        return self._accounts

    def get_account_summary(self, acct_id: str, timeout: float = 10) -> Dict[str, Any]:
        """获取账户摘要（净值、现金、购买力等）。"""
        self._summary_event.clear()
        self._account_summary = {}
        req_id = self._next_req_id()
        self.reqAccountSummary(req_id, 'All',
                               'NetLiquidation,TotalCashValue,BuyingPower,GrossPositionValue,'
                               'AvailableFunds,MaintMarginReq,UnrealizedPnL,RealizedPnL,'
                               'ExcessLiquidity,Cushion,AccruedCash')
        if not self._summary_event.wait(timeout=timeout):
            logger.warning('获取账户摘要超时')
        self.cancelAccountSummary(req_id)
        return self._account_summary

    def get_positions(self, acct_id: str = None, timeout: float = 10) -> List[Dict]:
        """获取持仓列表。如指定 acct_id 则只返回该账户的持仓。"""
        self._positions_event.clear()
        self._positions = []
        self.reqPositions()
        if not self._positions_event.wait(timeout=timeout):
            logger.warning('获取持仓超时')
        self.cancelPositions()
        if acct_id:
            return [p for p in self._positions if p['account'] == acct_id]
        return self._positions

    # ── 公开方法：合约与行情 ──────────────────────────────

    def search_contract(self, symbol: str, sec_type: str = 'STK',
                        exchange: str = 'SMART', currency: str = 'USD',
                        timeout: float = 10) -> List[Dict]:
        """查询合约详情，返回含 conId 的字典列表。"""
        self._contract_event.clear()
        self._contract_details = []
        contract = Contract()
        contract.symbol = symbol
        contract.secType = sec_type
        contract.exchange = exchange
        contract.currency = currency
        req_id = self._next_req_id()
        self.reqContractDetails(req_id, contract)
        if not self._contract_event.wait(timeout=timeout):
            logger.warning('查询合约 %s 超时', symbol)
        return self._contract_details

    def get_market_data(self, contract: Contract, timeout: float = 10) -> Dict[str, Any]:
        """获取行情快照（last、bid、ask、volume 等）。"""
        self._market_event.clear()
        self._market_data = {}
        req_id = self._next_req_id()
        self.reqMktData(req_id, contract, '', True, False, [])
        if not self._market_event.wait(timeout=timeout):
            logger.warning('获取行情快照超时')
        return self._market_data

    # ── 公开方法：历史数据 ────────────────────────────────

    def get_historical_bars(self, contract: Contract,
                            duration: str = '1 Y', bar_size: str = '1 day',
                            what_to_show: str = 'TRADES',
                            timeout: float = 30) -> Optional[pd.DataFrame]:
        """获取历史 K 线数据，返回 DataFrame(date, open, high, low, close, volume)。"""
        self._historical_event.clear()
        self._historical_bars = []
        req_id = self._next_req_id()
        self._req_errors.pop(req_id, None)
        self._active_hist_req_id = req_id
        self.reqHistoricalData(
            reqId=req_id,
            contract=contract,
            endDateTime='',
            durationStr=duration,
            barSizeSetting=bar_size,
            whatToShow=what_to_show,
            useRTH=1,
            formatDate=1,
            keepUpToDate=False,
            chartOptions=[],
        )
        if not self._historical_event.wait(timeout=timeout):
            logger.warning('获取历史数据超时')
            return None
        if not self._historical_bars:
            return None
        return pd.DataFrame(self._historical_bars)

    def get_historical_bars_range(self, contract: Contract,
                                  interval: str,
                                  start: Optional[str] = None,
                                  end: Optional[str] = None,
                                  what_to_show: str = 'TRADES',
                                  use_rth: bool = True,
                                  pacing_sleep: float = 1.0,
                                  per_chunk_timeout: float = 30.0,
                                  max_retries: int = 2,
                                  backoff_seconds: float = 30.0) -> Optional[pd.DataFrame]:
        """按 [start, end] 范围分段拉取历史 K 线，自动拼接去重。

        - interval: '1d' / '1h' / '30m' / '15m' / '5m' / '1m'
        - start/end: 'YYYY-MM-DD' 或 None（None=默认最早回溯 / 当前时间）
        - 返回 DataFrame(date, open, high, low, close, volume)，按 date 升序去重；所有段失败返回 None
        - 对错误 165（pacing violation）指数退避重试，最多 max_retries 次
        - 对错误 366（无数据）跳过该段不重试
        """
        if interval not in IB_INTERVAL_SPEC:
            logger.error('不支持的 interval=%s，可选：%s', interval, list(IB_INTERVAL_SPEC))
            return None
        bar_size, _, _ = IB_INTERVAL_SPEC[interval]
        chunks = _plan_chunks(interval, start, end)

        all_bars: List[Dict] = []
        any_success = False
        for idx, (end_dt, duration) in enumerate(chunks):
            attempt = 0
            while True:
                self._historical_event.clear()
                self._historical_bars = []
                req_id = self._next_req_id()
                self._req_errors.pop(req_id, None)
                self._active_hist_req_id = req_id
                try:
                    self.reqHistoricalData(
                        reqId=req_id,
                        contract=contract,
                        endDateTime=end_dt,
                        durationStr=duration,
                        barSizeSetting=bar_size,
                        whatToShow=what_to_show,
                        useRTH=1 if use_rth else 0,
                        formatDate=1,
                        keepUpToDate=False,
                        chartOptions=[],
                    )
                except Exception as e:
                    logger.warning('分段 %d/%d reqHistoricalData 提交失败：%s', idx + 1, len(chunks), e)
                    break

                if not self._historical_event.wait(timeout=per_chunk_timeout):
                    logger.warning('分段 %d/%d 超时 (end=%s, dur=%s)',
                                   idx + 1, len(chunks), end_dt or 'now', duration)
                    break

                err = self._req_errors.pop(req_id, None)
                if err is not None:
                    code, msg = err
                    if code in _PACING_ERROR_CODES and attempt < max_retries:
                        wait_s = backoff_seconds * (2 ** attempt)
                        logger.warning('分段 %d/%d pacing [%d] %s — %.0fs 后重试（%d/%d）',
                                       idx + 1, len(chunks), code, msg, wait_s, attempt + 1, max_retries)
                        time.sleep(wait_s)
                        attempt += 1
                        continue
                    # 不可重试 / 已耗尽重试：跳过该段
                    logger.warning('分段 %d/%d 失败 [%d] %s — 跳过',
                                   idx + 1, len(chunks), code, msg)
                    break

                # 成功
                if self._historical_bars:
                    all_bars.extend(self._historical_bars)
                any_success = True
                break

            # 段间限速（最后一段后也 sleep，避免后续批量调用贴近上限）
            if pacing_sleep > 0 and idx < len(chunks) - 1:
                time.sleep(pacing_sleep)

        if not any_success and not all_bars:
            return None
        if not all_bars:
            # 请求成功但无数据
            return pd.DataFrame(columns=['date', 'open', 'high', 'low', 'close', 'volume'])

        df = pd.DataFrame(all_bars)
        # 去重按 date，保留最新一次（后出现的覆盖前面的），再排序
        df = df.drop_duplicates(subset=['date'], keep='last').sort_values('date').reset_index(drop=True)
        return df

    # ── 公开方法：订单 ────────────────────────────────────

    def place_order(self, contract: Contract, action: str, qty: int,
                    order_type: str = 'MKT', price: float = None) -> int:
        """下单，返回订单 ID。"""
        order = Order()
        order.action = action
        order.totalQuantity = qty
        order.orderType = order_type
        order.tif = 'DAY'
        if order_type == 'LMT' and price is not None:
            order.lmtPrice = price

        order_id = self.next_order_id
        self.placeOrder(order_id, contract, order)
        self.next_order_id += 1
        logger.info('已提交订单 [%d]: %s %s %d @ %s', order_id, action, contract.symbol, qty, order_type)
        return order_id

    def cancel_order(self, order_id: int):
        """撤单。"""
        from ibapi.order_cancel import OrderCancel
        self.cancelOrder(order_id, OrderCancel())
        logger.info('已撤销订单 [%d]', order_id)

    def get_open_orders(self, timeout: float = 10) -> List[Dict]:
        """获取未成交订单列表。"""
        self._orders_event.clear()
        self._open_orders = []
        self.reqOpenOrders()
        if not self._orders_event.wait(timeout=timeout):
            logger.warning('获取挂单超时')
        return self._open_orders

    def get_executions(self, symbol: str = None, timeout: float = 10) -> List[Dict]:
        """获取成交明细。可选按 symbol 过滤。"""
        from ibapi.execution import ExecutionFilter
        self._executions_event.clear()
        self._executions = []
        req_id = self._next_req_id()
        exec_filter = ExecutionFilter()
        if symbol:
            exec_filter.symbol = symbol
        self.reqExecutions(req_id, exec_filter)
        if not self._executions_event.wait(timeout=timeout):
            logger.warning('获取成交记录超时')
        return self._executions

    # ── 公开方法：期权 ────────────────────────────────────

    def get_option_chain(self, symbol: str, exchange: str = '',
                         timeout: float = 15) -> List[Dict]:
        """获取期权链结构（每个交易所一组到期日 + 行权价列表）。"""
        details = self.search_contract(symbol, sec_type='STK')
        if not details:
            logger.warning('%s: 未找到底层股票合约', symbol)
            return []
        underlying_conid = details[0]['conId']
        self._opt_params_event.clear()
        self._opt_params = []
        req_id = self._next_req_id()
        self.reqSecDefOptParams(req_id, symbol, exchange, 'STK', underlying_conid)
        if not self._opt_params_event.wait(timeout=timeout):
            logger.warning('%s: 期权链查询超时', symbol)
        return self._opt_params

    def get_option_quote(self, option_contract: Contract, timeout: float = 8) -> Dict[str, Any]:
        """获取期权 bid/ask/last + IV/delta（合并 tickPrice 与 tickOptionComputation）。"""
        self._market_event.clear()
        self._market_data = {}
        req_id = self._next_req_id()
        self._opt_compute.pop(req_id, None)
        # snapshot 不支持 genericTickList，传空串只取 bid/ask/last（Greeks 需 streaming，本函数省略）
        self.reqMktData(req_id, option_contract, '', True, False, [])
        if not self._market_event.wait(timeout=timeout):
            logger.warning('%s %s %s%s: 期权报价超时',
                           option_contract.symbol,
                           option_contract.lastTradeDateOrContractMonth,
                           option_contract.strike, option_contract.right)
        quote = dict(self._market_data)
        # 合并 Greeks（优先 MODEL=13，然后 LAST=12 / ASK=11 / BID=10）
        comp_map = self._opt_compute.get(req_id, {})
        for tt in (13, 12, 11, 10):
            entry = comp_map.get(tt)
            if not entry:
                continue
            for k in ('delta', 'impliedVol', 'gamma', 'vega', 'theta', 'undPrice'):
                if quote.get(k) is None and entry.get(k) is not None:
                    quote[k] = entry[k]
            if quote.get('delta') is not None and quote.get('impliedVol') is not None:
                break
        return quote

    # ── 公开方法：健康检查 ────────────────────────────────

    def health_check(self) -> Dict[str, Any]:
        """检查连接状态，不抛出异常。"""
        connected = self.isConnected()
        return {
            'connected': connected,
            'authenticated': connected,
            'error': '' if connected else 'IB Gateway 未连接',
        }


# ── 共享连接 ──────────────────────────────────────────────

_clients: Dict[Tuple[str, int, int], IBClient] = {}
_clients_lock = threading.Lock()


def get_client(host: str = '127.0.0.1', port: int = 7496, client_id: int = 1) -> IBClient:
    """返回该地址的共享连接，没有或已断开则新建。

    **必须按地址区分**：过去全进程只留一个连接，先连过实盘（如 IB 数据源）再来要模拟盘，
    拿到的仍是实盘连接，模拟单就会下到实盘。
    """
    key = (host, port, client_id)
    with _clients_lock:
        client = _clients.get(key)
        if client is None or not client.isConnected():
            client = IBClient(host, port, client_id)
            if not client.start():
                raise ConnectionError('无法连接 IB Gateway')
            _clients[key] = client
        return client


def peek_client(host: str, port: int, client_id: int) -> Optional[IBClient]:
    """该地址已有的连接，没有返回 None。不会新建连接，供健康检查用。"""
    return _clients.get((host, port, client_id))


def make_contract(symbol: str, sec_type: str = 'STK',
                  exchange: str = 'SMART', currency: str = 'USD') -> Contract:
    """构建 ibapi Contract 对象的便捷函数。"""
    c = Contract()
    c.symbol = symbol
    c.secType = sec_type
    c.exchange = exchange
    c.currency = currency
    return c


if __name__ == '__main__':
    import argparse
    from ib_connect.config import add_ib_args, config_from_args

    logging.basicConfig(level=logging.INFO,
                        format='%(asctime)s [%(levelname)s] %(name)s - %(message)s',
                        datefmt='%Y-%m-%d %H:%M:%S')
    parser = argparse.ArgumentParser(description='IB TWS 连接自检')
    add_ib_args(parser)
    args = parser.parse_args()

    cfg = config_from_args(args)
    logger.info('IB 连接配置：%s', cfg.describe())
    client = IBClient(cfg.host, cfg.port, cfg.client_id)
    if client.start():
        accounts = client.get_accounts()
        logger.info('账户列表：%s', accounts)
        client.stop()
    else:
        logger.error('连接失败 — 请确认 TWS 或 IB Gateway 已启动')
