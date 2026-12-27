"""运行期开关 API（薄路由）。

按仓库既有约定：路由只做 HTTP 外壳，存储逻辑在 crawler/db/settings.py。
开关由 scheduler（crawler 进程）读取，故存储层必须归 crawler，不能倒挂在 server。

鉴权由 main.py 的全局 auth_middleware 统一处理（非白名单路径一律要 X-API-Token），
故此处无需再挂依赖。
"""
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from crawler.db.settings import get_notify_flags, set_notify_flag

router = APIRouter()


class NotifyFlagUpdate(BaseModel):
    key: str
    enabled: bool


@router.get('/notify')
def list_notify_flags():
    """全部通知开关的当前状态。"""
    return {'flags': get_notify_flags()}


@router.put('/notify')
def update_notify_flag(req: NotifyFlagUpdate):
    """改单个开关。未知 key 返回 400 而非静默忽略——静默会让人以为已生效。"""
    try:
        set_notify_flag(req.key, req.enabled)
    except KeyError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {'ok': True, 'flags': get_notify_flags()}
