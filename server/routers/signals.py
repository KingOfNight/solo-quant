"""运行中信号策略 API（薄路由）。逻辑在 server/services/signals.py。

鉴权由 main.py 的全局 auth_middleware 统一处理。
"""
from fastapi import APIRouter

from server.services.signals import live_signals, push_now

router = APIRouter()


@router.get('/live')
def get_live_signals():
    """全部运行中信号策略的当前状态（现算，约 0.3s）。"""
    return live_signals()


@router.post('/push')
def trigger_push():
    """立即推送一次到 Telegram。已关闭推送开关的策略会被跳过并如实标注。"""
    return push_now()
