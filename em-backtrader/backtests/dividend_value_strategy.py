"""股息底仓·波动择仓 —— backtrader 适配层。

**与其他适配器的关键差异：本策略在除权日给账户加现金。**

高股息银行股的收益有 6~7 成来自股息（2018-01 至今：招行 62%、工行 72%），
而库里的 OHLCV 是不复权价——除权日价格直接扣掉分红。若不把这笔现金记回来，
回测会系统性低估收益，且把除权日的价格跳空当成"暴跌"（旧的网格与均值回归
策略正是因此在除权日误触发买入信号）。

做法不是喂调整后的价格序列，而是**照现实来**：持股者在除权日拿到现金分红，
broker 加现金即可。这样价格序列始终是真实可成交价，总收益自然浮现。

⚠️ 不要改用 akshare 的 adjust='hfq' 省事——实测该序列与不复权互不自洽，
详见 strategies/dividend_value.py 的"数据陷阱"一节。

股息税：A 股持股满 1 年免征，1 个月~1 年 10%，不足 1 个月 20%。本策略底仓
长期持有，故按免税计（未建模）。若你频繁进出，实际到手会低于回测。
"""
import os
import sys
from collections import deque
from statistics import median

import backtrader as bt

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from framework import run_strategy_cli, strategy
from strategies.dividend_value import (
    LOT_SIZE, NAME, PARAMS, dividend_yield, percentile_rank, should_rebalance,
    target_weight, ttm_dividend, vol_scaler,
)

#: 计算 20 日已实现波动所需的收益样本数
_VOL_WINDOW = 20
#: 波动率参考值（扩展中位数）至少需要多少个观测才可用——太少则中位数不稳
_VOL_MIN_OBS = 504


@strategy(NAME, **PARAMS)
class DividendValueStrategy(bt.Strategy):
    """按波动率（可选叠加股息率分位）调节仓位，底仓永不清零。

    不预测涨跌：两票日收益自相关实测 ≈0。信号只回答"该拿多少"，不回答"该不该拿"。
    """

    def log(self, txt, dt=None):
        dt = dt or self.datas[0].datetime.date(0)
        print(f'{dt.isoformat()}, {txt}')

    def __init__(self):
        self.dataclose = self.datas[0].close
        self.order = None
        self._rets = deque(maxlen=_VOL_WINDOW)
        self._vol_hist = []          # 历次 20 日年化波动，用于取扩展中位数
        self._dy_hist = []           # 历次 TTM 股息率，用于取分位
        self._div_total = 0.0        # 累计已入账分红，报告用
        self._n_rebalance = 0        # 调仓次数——本策略的换手指标
        self._ex_dates, self._dps = self._load_dividends()
        self._warm_up()

    # ── 分红 ────────────────────────────────────────────────

    def _load_dividends(self):
        """取该标的的分红事件。取不到时降级为"无分红"并**显著告警**。

        降级不是静默的：没有分红数据时本策略的回测会低估 6~7 成收益，
        必须让看结果的人知道，而不是让他误以为策略本身不行。
        """
        ticker = getattr(self.data, '_name', '') or ''
        if not ticker:
            self.log('⚠️ 数据源未带标的代码，无法取分红 —— 回测将不含股息，收益被严重低估')
            return [], []
        try:
            project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            if project_root not in sys.path:
                sys.path.insert(0, project_root)
            from crawler.sources.akshare_dividend import fetch_dividends
            divs = fetch_dividends(ticker)
        except Exception as e:
            self.log(f'⚠️ 分红数据取用失败（{e}）—— 回测将不含股息，收益被严重低估')
            return [], []
        if not divs:
            self.log(f'⚠️ {ticker} 无分红记录 —— 若为高股息标的，请检查数据源')
            return [], []
        self.log(f'已载入 {ticker} 分红 {len(divs)} 笔（{divs[0].ex_date} ~ {divs[-1].ex_date}）')
        return [d.ex_date for d in divs], [d.dps for d in divs]

    # ── 信号预热 ────────────────────────────────────────────

    def _warm_up(self):
        """用回测窗口**之前**的行情把波动/股息率历史灌满。

        波动率参考值需要 504 个观测才可用。若只喂 fromdate 之后的数据，前两年
        vol_scale 恒为 None、策略只能趴在底仓——实测工行 10 年窗口因此少赚约
        2.4pp/年，那是回测起点的假象，不是策略的性质。

        用窗口之前的数据不构成前视：那都是当时已经发生的事实。取不到就照常降级
        （前期停在底仓），只是会低估策略表现。
        """
        ticker = getattr(self.data, '_name', '') or ''
        start = getattr(self.data.p, 'fromdate', None)
        if not ticker or not start:
            return
        try:
            project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            if project_root not in sys.path:
                sys.path.insert(0, project_root)
            from crawler.db.database import query_prices
            hist = query_prices(ticker, end=start.strftime('%Y-%m-%d'), interval='1d')
        except Exception as e:
            self.log(f'⚠️ 预热数据取用失败（{e}）—— 回测前期将停在底仓')
            return
        if hist is None or hist.empty:
            self.log('⚠️ 回测起点之前无历史数据 —— 前期将停在底仓，策略表现被低估')
            return

        hist = hist[~hist.index.duplicated(keep='last')].sort_index()
        closes = [float(c) for c in hist['close'].tolist()]
        dates = [d.date() for d in hist.index]
        prev = None
        for d, c in zip(dates, closes):
            if c <= 0:
                continue
            if prev:
                self._rets.append((c + self._dps_on(d)) / prev - 1)   # 同样还原除权跳空
            prev = c
            if len(self._rets) == _VOL_WINDOW:
                mean = sum(self._rets) / _VOL_WINDOW
                var = sum((r - mean) ** 2 for r in self._rets) / _VOL_WINDOW
                vol = (var ** 0.5) * (252 ** 0.5)
                if vol > 0:
                    self._vol_hist.append(vol)
            dy = dividend_yield(ttm_dividend(self._ex_dates, self._dps, d), c)
            if dy is not None:
                self._dy_hist.append(dy)
        self.log(f'信号预热：{len(self._vol_hist)} 个波动观测 / {len(self._dy_hist)} 个股息率观测'
                 f'（截至 {dates[-1] if dates else "—"}）')

    def _dps_on(self, day) -> float:
        """该日除权的每股分红合计（无则 0）。用于把除权跳空从收益率中还原。"""
        if not self._ex_dates:
            return 0.0
        return sum(d for ex, d in zip(self._ex_dates, self._dps) if ex == day)

    def _credit_dividend(self, today) -> float:
        """除权日按当日持股数派现入账，返回本次到账现金。

        用 self.position.size：backtrader 里订单于次一 bar 成交，故除权日 bar 上
        看到的持仓正是股权登记日收盘时的持仓，与实际派息口径一致。
        """
        if not self._ex_dates or not self.position.size:
            return 0.0
        got = 0.0
        for ex, dps in zip(self._ex_dates, self._dps):
            if ex == today:
                cash = self.position.size * dps
                self.broker.add_cash(cash)
                self._div_total += cash
                got += cash
                self.log(f'派息入账 {dps:.4f}/股 × {self.position.size} 股 = ¥{cash:,.2f}')
        return got

    # ── 信号 ────────────────────────────────────────────────

    def _update_signals(self, today, price):
        """推进波动与股息率的历史序列，返回 (dy_rank, vol_scale)。

        两者都只用**截至今日**的数据：股息率只累计除权日 <= 今日的分红，
        分位与中位数只取本次之前累积的历史 —— 无前视。
        """
        if len(self.dataclose) > 1 and self.dataclose[-1]:
            # **必须把除权跳空还原**：不复权价在除权日直接扣掉分红，若照单全收，
            # 一次 -4~5% 的假跌会污染此后 20 天的波动估计，让策略在每次分红后
            # 无谓砍仓。这与旧策略在除权日误触发买入是同一个根因。
            self._rets.append((price + self._dps_on(today)) / self.dataclose[-1] - 1)

        vol_scale = None
        if len(self._rets) == _VOL_WINDOW:
            mean = sum(self._rets) / _VOL_WINDOW
            var = sum((r - mean) ** 2 for r in self._rets) / _VOL_WINDOW
            vol = (var ** 0.5) * (252 ** 0.5)
            if vol > 0:
                # 先用既往历史算参考值，再把今日并入 —— 避免今日影响自己的基准
                if len(self._vol_hist) >= _VOL_MIN_OBS:
                    vol_scale = vol_scaler(vol, median(self._vol_hist))
                self._vol_hist.append(vol)

        dy = dividend_yield(ttm_dividend(self._ex_dates, self._dps, today), price)
        rank = None
        if dy is not None:
            window = int(self.params.dy_window_days)
            rank = percentile_rank(self._dy_hist[-window:], dy)
            self._dy_hist.append(dy)
        return rank, vol_scale

    # ── 主循环 ──────────────────────────────────────────────

    def next(self):
        today = self.datas[0].datetime.date(0)
        price = float(self.dataclose[0])
        div_cash = self._credit_dividend(today)

        if self.order or price <= 0:
            return

        rank, vol_scale = self._update_signals(today, price)
        target = target_weight(rank, vol_scale,
                               core_weight=float(self.params.core_weight),
                               vol_weight=float(self.params.vol_weight))

        total = self.broker.getvalue()
        held = self.position.size
        current_w = (held * price / total) if total > 0 else 0.0

        # 股息再投**不受再平衡带约束**：股息占这两只票总收益的 6~7 成，若等着
        # 带被撞破再投，现金会闲置数年（实测 10 年窗口因此少赚约 2.3pp/年）。
        # 一年只有 1~2 次除权，多出的这 1~2 笔交易人工完全负担得起。
        if div_cash > 0 and current_w < target:
            lots = int(div_cash / (price * LOT_SIZE))
            if lots > 0:
                self.log(f'股息再投 BUY {lots * LOT_SIZE} @ {price:.3f}')
                self.order = self.buy(size=lots * LOT_SIZE)
                self._n_rebalance += 1
                return

        if not should_rebalance(current_w, target, float(self.params.rebalance_band)):
            return

        delta = int((total * target / price - held) // LOT_SIZE) * LOT_SIZE
        if delta > 0:
            # 留 1% 缓冲覆盖佣金与次日开盘跳空，不够就少买一手
            while delta > 0 and self.broker.getcash() < delta * price * 1.01:
                delta -= LOT_SIZE
            if delta > 0:
                self.log(f'加仓 {current_w:.0%}→{target:.0%}  BUY {delta} @ {price:.3f}')
                self.order = self.buy(size=delta)
                self._n_rebalance += 1
        elif delta < 0:
            delta = max(delta, -held)
            if delta < 0:
                self.log(f'减仓 {current_w:.0%}→{target:.0%}  SELL {-delta} @ {price:.3f}')
                self.order = self.sell(size=-delta)
                self._n_rebalance += 1

    def notify_order(self, order):
        if order.status in (order.Submitted, order.Accepted):
            return
        if order.status in (order.Canceled, order.Margin, order.Rejected):
            self.log('订单取消/保证金不足/拒绝')
        self.order = None

    def stop(self):
        # backtrader 的「总交易次数」只统计已平仓回合，而本策略底仓永不清零 →
        # 那个指标恒为 0。调仓次数才是本策略真实的换手度量，单独打出来。
        self.log(f'调仓次数 {self._n_rebalance} 次')
        if self._div_total:
            self.log(f'累计派息入账 ¥{self._div_total:,.2f}'
                     f'（占最终净值 {self._div_total / max(self.broker.getvalue(), 1):.1%}）')


if __name__ == '__main__':
    run_strategy_cli(DividendValueStrategy)
