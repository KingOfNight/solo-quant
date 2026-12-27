"""实盘账户快照采集器（launchd 盘中定时多次 + 收盘后触发）。

复用 server.services.portfolio.get_portfolio_snapshot() 拉账户+持仓，写入
server/app.db 的 account_snapshots / position_snapshots；计算自峰值回撤，超阈值
经 Telegram 告警（跨进程去抖）；IB 连不上则不写库、仅告警。
"""
import json
import os
import sys

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT_ROOT)

from server.services.portfolio import get_portfolio_snapshot
from server.services import snapshots_db
from utils.notifier import send_message, is_configured

_DRAWDOWN_THRESHOLD = -15.0   # 回撤告警阈值（%）
_DEBOUNCE_DELTA = 3.0         # 需较上次再恶化 ≥3% 才复报
_STATE_FILE = os.path.join(PROJECT_ROOT, 'scripts', '.snapshot_alert_state.json')


def _read_last_dd():
    try:
        with open(_STATE_FILE, encoding='utf-8') as f:
            return json.load(f).get('last_dd')
    except Exception:
        return None


def _write_last_dd(dd):
    try:
        with open(_STATE_FILE, 'w', encoding='utf-8') as f:
            json.dump({'last_dd': dd}, f)
    except Exception:
        pass


def _clear_state():
    try:
        os.remove(_STATE_FILE)
    except OSError:
        pass


def _maybe_alert_drawdown(acct_id, nlv, peak):
    if not peak or peak <= 0:
        return
    dd = (nlv - peak) / peak * 100
    if dd <= _DRAWDOWN_THRESHOLD:
        last = _read_last_dd()
        if last is None or dd <= last - _DEBOUNCE_DELTA:
            msg = (f'⚠️ <b>实盘回撤告警</b>\n账户 {acct_id}\n'
                   f'当前净值 {nlv:,.2f}\n历史峰值 {peak:,.2f}\n回撤 {dd:.2f}%')
            if is_configured():
                send_message(msg, parse_mode='HTML')
            print(f'[告警] 回撤 {dd:.2f}%（阈值 {_DRAWDOWN_THRESHOLD}%）')
            _write_last_dd(round(dd, 2))
        else:
            print(f'回撤 {dd:.2f}%（已告警且未再恶化 ≥{_DEBOUNCE_DELTA}%，跳过）')
    else:
        _clear_state()
        print(f'回撤 {dd:.2f}%，未触阈值')


def main() -> int:
    """返回退出码。0=成功，1=IB 不可达。"""
    snapshots_db.init_snapshot_tables()
    try:
        snap = get_portfolio_snapshot()
    except Exception as e:
        msg = f'⚠️ <b>实盘快照采集失败</b>\nIB 不可达：{e}'
        if is_configured():
            send_message(msg, parse_mode='HTML')
        print(f'[采集失败] IB 不可达：{e}')
        return 1

    account = snap['account']
    positions = snap['positions']
    ts = snapshots_db.insert_snapshot(account, positions)
    acct_id = account.get('id') or 'unknown'
    nlv = account.get('net_liquidation') or 0.0
    print(f'[{ts}] 账户 {acct_id} 净值 {nlv:,.2f}，持仓 {len(positions)} 条已落库')

    peak = snapshots_db.peak_net_liquidation(acct_id)
    _maybe_alert_drawdown(acct_id, nlv, peak)
    return 0


if __name__ == '__main__':
    # ibapi 的非守护读线程会让进程在 main() 后挂住、占死 client_id；
    # 一次性任务用 os._exit 立即退出（DB 已 commit、Telegram 同步发完，安全）。
    code = main()
    sys.stdout.flush()
    os._exit(code)
