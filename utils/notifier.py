"""Telegram 通知工具：在订单成交时把详情推送到手机。

配置：项目根 config.json（已 gitignore）
    {
      "telegram": {
        "bot_token": "<BotFather 创建机器人后给的 token>",
        "chat_id":   "<接收消息的 chat id>"
      }
    }

获取 chat_id：
    1. 在 Telegram 找到 @BotFather → /newbot 创建机器人
    2. 把机器人加入聊天后给它发任意消息
    3. 浏览器访问 https://api.telegram.org/bot<TOKEN>/getUpdates
       响应中 result[].message.chat.id 就是 chat_id

未配置时静默跳过，不影响交易主流程。
"""
import json
import logging
import threading
from pathlib import Path
from typing import Optional

import requests

logger = logging.getLogger(__name__)

API_BASE = 'https://api.telegram.org'
_CONFIG_PATH = Path(__file__).resolve().parent.parent / 'config.json'
_session = requests.Session()


def _credentials() -> Optional[tuple]:
    if not _CONFIG_PATH.exists():
        return None
    try:
        with open(_CONFIG_PATH, 'r', encoding='utf-8') as f:
            cfg = json.load(f) or {}
    except Exception as e:
        logger.warning('读取 config.json 失败：%s', e)
        return None
    tg = cfg.get('telegram') or {}
    token = tg.get('bot_token')
    chat_id = tg.get('chat_id')
    if not token or not chat_id:
        return None
    return token, str(chat_id)


def is_configured() -> bool:
    return _credentials() is not None


def send_message(text: str, parse_mode: str = 'HTML', timeout: float = 5.0) -> bool:
    """同步发送一条文本消息。失败仅记日志，不抛异常。"""
    creds = _credentials()
    if creds is None:
        return False
    token, chat_id = creds
    url = f'{API_BASE}/bot{token}/sendMessage'
    payload = {
        'chat_id': chat_id,
        'text': text,
        'parse_mode': parse_mode,
        'disable_web_page_preview': True,
    }
    try:
        resp = _session.post(url, json=payload, timeout=timeout)
        if resp.status_code != 200:
            logger.warning('Telegram 推送失败 HTTP %s: %s', resp.status_code, resp.text[:200])
            return False
        return True
    except Exception as e:
        logger.warning('Telegram 推送异常：%s', e)
        return False


def send_async(text: str) -> None:
    """异步发送（fire-and-forget）。用在交易回调里避免阻塞 IB 消息线程。"""
    if not is_configured():
        return
    threading.Thread(target=send_message, args=(text,), daemon=True).start()


def format_fill(symbol: str, side: str, shares: float, price: float,
                time_str: Optional[str] = None,
                account: Optional[str] = None) -> str:
    """格式化一条成交通知。side ∈ {'BOT', 'SLD'} 来自 IB execDetails。"""
    emoji = '🟢' if side == 'BOT' else '🔴'
    action = '买入' if side == 'BOT' else '卖出'
    notional = shares * price
    lines = [
        f'{emoji} <b>{action} {symbol}</b>',
        f'数量: {shares:g}  成交价: ${price:.4f}',
        f'金额: ${notional:,.2f}',
    ]
    if time_str:
        lines.append(f'时间: {time_str}')
    if account:
        lines.append(f'账户: {account}')
    return '\n'.join(lines)
