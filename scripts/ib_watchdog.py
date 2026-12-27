"""IB Gateway 看门狗：检查 API 端口是否在 LISTEN，掉线/恢复时 Telegram 告警。

只在状态**变化**时告警（up→down 报警、down→up 报恢复），不刷屏。用 lsof 查
本机 LISTEN 状态，不与 Gateway 建立 API 连接（不产生连接噪音）。

由 launchd（com.quant.ibwatch）在美股时段每 30 分钟触发；比"采集时才发现"更早。
端口默认取 IB_GATEWAY_PORT（未设时按 ib_connect 配置的 active 账户端口）。
"""
import os
import shutil
import subprocess
import sys

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT_ROOT)

from utils.notifier import send_message, is_configured

_STATE_FILE = os.path.join(PROJECT_ROOT, 'scripts', '.ibwatch_state')


def _lsof_bin() -> str:
    """定位 lsof 绝对路径。launchd 注入的 PATH 不含 /usr/sbin（lsof 所在），
    直接用 'lsof' 会 FileNotFoundError，看门狗形同虚设——故显式兜底绝对路径。"""
    return (shutil.which('lsof')
            or next((p for p in ('/usr/sbin/lsof', '/usr/bin/lsof') if os.path.exists(p)),
                    'lsof'))


def _resolve_port() -> int:
    env = os.environ.get('IB_GATEWAY_PORT')
    if env:
        return int(env)
    try:
        from ib_connect.config import load_ib_config
        return load_ib_config().port
    except Exception:
        return 4001


def _listening(port: int) -> bool:
    r = subprocess.run([_lsof_bin(), '-nP', f'-iTCP:{port}', '-sTCP:LISTEN'],
                       capture_output=True, text=True)
    return bool(r.stdout.strip())


def _read_state():
    try:
        with open(_STATE_FILE, encoding='utf-8') as f:
            return f.read().strip()  # 'up' / 'down'
    except Exception:
        return None


def _write_state(v: str):
    try:
        with open(_STATE_FILE, 'w', encoding='utf-8') as f:
            f.write(v)
    except Exception:
        pass


def main() -> int:
    port = _resolve_port()
    now = 'up' if _listening(port) else 'down'
    prev = _read_state()
    print(f'IB Gateway :{port} → {now}（上次 {prev or "无"}）')

    # 仅在"已知上次状态且发生变化"时告警；首次运行静默记录，避免误报恢复
    if prev is not None and now != prev:
        if now == 'down':
            msg = f'⚠️ <b>IB Gateway 掉线</b>\n端口 {port} 已无 LISTEN，实盘采集/连接将失败'
        else:
            msg = f'✅ <b>IB Gateway 已恢复</b>\n端口 {port} 重新 LISTEN'
        if is_configured():
            send_message(msg, parse_mode='HTML')
        print(f'[告警] 状态变化 {prev} → {now}')
    _write_state(now)
    return 0


if __name__ == '__main__':
    sys.exit(main())
