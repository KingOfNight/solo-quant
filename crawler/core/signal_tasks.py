"""策略信号推送任务（A 股收盘后由 scheduler 的 17:00 槽位调用）。

与下载/采集逻辑解耦：本模块只负责"算信号 + Telegram 推送"，数据是否新鲜由
调用方（scheduler.cn_signals_update 的拉取重试）保障，这里仅做过期告警兜底。
信号实现在 scripts/ 下（next_day_signal_bt / grid_signal / allocation_signal），与回测共用纯逻辑。
"""
import datetime
import os

import pandas as pd

from crawler.common.logger import get_logger
from crawler.db.settings import notify_enabled

logger = get_logger(__name__)

_SCRIPTS_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    'scripts',
)


def _scripts_on_path():
    """把 scripts/ 加进 sys.path（信号实现放在 scripts/ 下，非包结构）。"""
    import sys
    if _SCRIPTS_DIR not in sys.path:
        sys.path.insert(0, _SCRIPTS_DIR)


def _last_trading_day(today: str) -> str:
    """返回 <= today 的最近 A 股交易日；用于新鲜度判断，避免周末/节假日误报过期。

    交易日历不可用时回退为日历 today（保守：宁可误报也不漏报）。
    """
    try:
        import akshare as ak
        cal = ak.tool_trade_date_hist_sina()
        dates = pd.to_datetime(cal['trade_date']).dt.strftime('%Y-%m-%d')
        valid = dates[dates <= today]
        if len(valid):
            return valid.iloc[-1]
    except Exception:
        logger.warning('交易日历获取失败，新鲜度判断回退为日历今天')
    return today


def signals_update():
    """计算 A 股均值回归策略最新信号并通过 Telegram 推送。

    依赖：scripts/next_day_signal_bt.py 中的 compute_signals + format_telegram；
    Telegram 未配置时静默跳过。

    返回 True=已送达、False=推送失败或出错、None=按开关/配置主动跳过。
    下面两个信号任务同此约定——调度槽位据此判断某信号日是否「已推送过」。
    """
    logger.info('开始信号生成（A 股均值回归）...')
    try:
        _scripts_on_path()
        from next_day_signal_bt import compute_signals, format_telegram
        from utils.notifier import send_message, is_configured

        results = compute_signals()
        today = datetime.date.today().strftime('%Y-%m-%d')
        reference_day = _last_trading_day(today)  # 与最近交易日比，避免周末/节假日误报
        stale_dates = set()
        for r in results:
            snap = r['snapshot']
            if snap is None:
                logger.warning('%s: 无数据，跳过', r['cfg']['ticker'])
                continue
            label = ('买入' if r['enter'] else '卖出' if r['exit']
                     else '持有' if r['in_pos'] else '观望')
            logger.info('%s 信号 %s（信号日=%s, close=%.3f, RSI=%.1f）',
                        r['cfg']['ticker'], label, snap['date'], snap['close'], snap['rsi'])
            if snap['date'] < reference_day:
                stale_dates.add(snap['date'])

        if not notify_enabled('notify.mean_reversion'):
            logger.info('均值回归推送开关已关闭，跳过')
            return
        if not is_configured():
            logger.warning('Telegram 未配置，跳过推送')
            return
        text = format_telegram(results)
        # 数据新鲜度护栏：信号日早于最近交易日，说明当日数据未入库，明确告警而非伪装最新
        if stale_dates:
            logger.warning('信号基于过期数据（信号日 %s < 最近交易日 %s），数据源拉取可能失败',
                           sorted(stale_dates), reference_day)
            text = (f'⚠️ <b>数据过期警告</b>：当前最新数据为 {sorted(stale_dates)[-1]}，'
                    f'最近交易日（{reference_day}）数据未入库，以下信号可能不是最新。\n\n' + text)
        ok = send_message(text, parse_mode='HTML')
        logger.info('Telegram 推送 %s', '成功' if ok else '失败')
        return bool(ok)
    except Exception:
        logger.exception('signals_update 失败')
        return False


def grid_signals_update():
    """计算深跌网格 补/卖档 到价信号并通过 Telegram 推送（与均值回归独立成条消息）。

    依赖：scripts/grid_signal.py 的 compute_signals + format_telegram；
    Telegram 未配置时静默跳过。数据新鲜度由同槽位的 signals_update 兜底告警。
    """
    logger.info('开始网格信号生成（深跌网格 补/卖档）...')
    try:
        _scripts_on_path()
        from grid_signal import compute_signals, format_telegram
        from utils.notifier import send_message, is_configured

        results = compute_signals()
        for r in results:
            cfg = r['cfg']
            if not r.get('snapshot'):
                logger.warning('%s: 网格无数据，跳过', cfg['ticker'])
                continue
            logger.info('%s 网格信号 %s（信号日=%s, close=%.3f, 参考价=%.3f, 持仓=%d档）',
                        cfg['ticker'], r['signal'], r['date'], r['close'], r['ref'], r['n_lots'])

        if not notify_enabled('notify.deep_grid'):
            logger.info('网格推送开关已关闭，跳过')
            return
        if not is_configured():
            logger.warning('Telegram 未配置，跳过网格推送')
            return
        ok = send_message(format_telegram(results), parse_mode='HTML')
        logger.info('网格信号 Telegram 推送 %s', '成功' if ok else '失败')
        return bool(ok)
    except Exception:
        logger.exception('grid_signals_update 失败')
        return False


def allocation_signals_update(force: bool = False):
    """固定配比：需要调仓才推送清单，平时不发（见 scripts/allocation_signal.py）。

    「没消息」是常态，所以**算不出来时必须告警**，否则故障和「不用调仓」看起来一样。
    数据没更新到最近交易日时先不判断，等下一轮；过期本身由 data_health 每天 20:00 告警。

    force=True（手动推送）时不需要调仓也发一条当前状态。清单确认送达后才更新持仓记录：
    推送失败的话记录不变，下一轮会重新算、重新推。返回值约定同上面两个任务。
    """
    logger.info('开始固定配比检查...')
    try:
        _scripts_on_path()
        from allocation_signal import compute, format_telegram, record
        from utils.notifier import is_configured, send_message

        r = compute()
        if not r['ok']:
            raise RuntimeError(r['reason'])
        reference_day = _last_trading_day(datetime.date.today().strftime('%Y-%m-%d'))
        stale = r['date'] < reference_day
        logger.info('固定配比（信号日=%s）：%s；%s', r['date'],
                    '、'.join(f'{t} {w * 100:.1f}%' for t, w in r['weights'].items()),
                    f"需要调仓 {r['trades']}" if r['trades'] else '不用调仓')
        if not force and (stale or not r['trades']):
            if stale:
                logger.warning('固定配比：数据只到 %s（最近交易日 %s），本轮不判断', r['date'], reference_day)
            return
        text = format_telegram(r)
        if stale:
            text = f"⚠️ <b>数据过期</b>：只到 {r['date']}，最近交易日是 {reference_day}。\n\n{text}"
    except Exception as e:
        logger.exception('allocation_signals_update 失败')
        _alert_allocation_failure(e)
        return False

    if not notify_enabled('notify.allocation'):
        logger.info('固定配比推送开关已关闭，跳过')
        return
    if not is_configured():
        logger.warning('Telegram 未配置，跳过固定配比推送')
        return
    ok = send_message(text, parse_mode='HTML')
    logger.info('固定配比 Telegram 推送 %s', '成功' if ok else '失败')
    if ok and r['trades'] and not stale:
        record(r)
    return bool(ok)


def _alert_allocation_failure(error: Exception) -> None:
    try:
        from html import escape

        from utils.notifier import send_message
        if notify_enabled('notify.allocation'):
            send_message(f'🔴 <b>固定配比计算失败</b>\n{escape(str(error))}\n\n'
                         f'<i>修好之前不会有调仓提醒，「没消息」不代表不用动。</i>', parse_mode='HTML')
    except Exception:
        logger.exception('固定配比失败告警也没发出去')


def activated_strategies_update():
    """已启用策略：手动模式推提醒，自动模式过风控后经 IB 下单。

    与上面三个「信号脚本」任务的区别：那些是**固定写死**的策略+标的，本任务处理
    的是用户在网页上主动启用的任意策略，配置存于 strategy_activations。

    安全边界（详见 ib_connect/risk.py）：自动下单只走 ib_connect.executor 这一条
    路径，四道闸门在其中强制生效；A 股会被降级为手动提醒而非静默丢弃。
    """
    logger.info('开始已启用策略执行...')
    try:
        from ib_connect.executor import run_all
        results = run_all()
        if not results:
            logger.info('没有启用中的策略，跳过')
            return
        for r in results:
            logger.info('%s @ %s [%s] → %s：%s', r['strategy_id'], r['ticker'],
                        r['mode'], r['action'], r.get('detail', ''))
    except Exception:
        logger.exception('activated_strategies_update 失败')


def data_correctness_update(intervals=None, label='日线'):
    """行情数据正确性抽样对账（与数据源比对）。

    与 data_health 分工：那个查「有没有、是不是最新」，本任务查「对不对」。
    2026-06-26 起 yf.download 的并发串位把 18 个美股标的全写错并持续两个多月，
    正是因为当时**没有任何一层做外部对账**——格式合法、无缺口、不过期。
    """
    logger.info('开始数据正确性对账（%s）...', label)
    try:
        from crawler.core.data_correctness import (check_correctness,
                                                   format_correctness_alert)
        results = check_correctness(intervals)
        bad = [r for r in results if r['status'] == 'corrupt']
        unknown = [r for r in results if r['status'] == 'unknown']
        logger.info('数据对账（%s）：%d 个序列，一致 %d，不符 %d，未能核对 %d',
                    label, len(results), len(results) - len(bad) - len(unknown),
                    len(bad), len(unknown))
        for r in bad:
            logger.error('%s %s 与数据源不符：%d/%d 根　%s',
                         r['ticker'], r['interval'], r['mismatches'],
                         r['overlap'], r['detail'])
        if not notify_enabled('notify.data_correctness'):
            logger.info('数据对账推送开关已关闭，跳过')
            return
        from utils.notifier import is_configured, send_message
        text = format_correctness_alert(results)
        if text:
            text = text.replace('数据正确性告警', f'数据正确性告警（{label}）', 1)
        if not text:
            logger.info('数据全部一致，无需告警')
            return
        if not is_configured():
            logger.warning('Telegram 未配置，跳过对账告警')
            return
        send_message(text, parse_mode='HTML')
    except Exception:
        logger.exception('data_correctness_update 失败')


def data_correctness_intraday_update():
    """分钟级数据正确性对账（周任务）。

    与日线对账分开跑的原因：分钟线序列数是日线的 4 倍、每条 bar 数上百，塞进
    17:00 槽位会把那一轮显著拖长；而 yfinance 对分钟数据只保留 60 天，周频足够
    在数据过期前发现问题。排在周六——美股休市，不与当日采集抢限流额度。
    """
    data_correctness_update(intervals=['1h', '30m', '15m', '5m'], label='分钟级')
