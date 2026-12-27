"""策略启用 API（薄路由）。存储在 crawler/db/activations.py。

鉴权由 main.py 的全局 auth_middleware 统一处理。

启用「自动下单」的门槛（walkforward 判定为 PASS、风控参数必填）在**存储层**
强制，不是在这里劝阻——那样任何调用方都绕不过，包括将来可能新增的入口。
"""
from typing import Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from crawler.db import activations as act_db
from ib_connect.risk import is_ib_tradable

router = APIRouter()


class ActivateReq(BaseModel):
    strategy_id: str
    ticker: str
    mode: str                       # manual | auto
    params: dict = {}
    strategy_version: Optional[int] = None
    config_name: Optional[str] = None
    config_version: Optional[int] = None
    wf_job_id: Optional[int] = None
    backtest_id: Optional[int] = None
    ib_account: str = 'paper'
    max_order_value: Optional[float] = None
    max_orders_per_day: Optional[int] = None
    whitelist: Optional[str] = None
    # 手动模式同样需要：信号是把策略按你的资金从历史起点重放出来的，
    # 资金不同会走出不同的交易史，进而给出不同（甚至相反）的信号。
    holding_shares: int = 0
    available_cash: float = 0.0
    # 重放起点：同样决定信号，应＝你实际开始执行该策略的日期
    replay_start: Optional[str] = None


class StatusReq(BaseModel):
    strategy_id: str
    ticker: str
    status: str                     # active | paused


def _verdict_of(wf_job_id: Optional[int]) -> Optional[str]:
    """从 walkforward 作业读判定。**由服务端查，不接受前端传入**——
    否则前端只要发一个 verdict='PASS' 就能绕过门槛。"""
    if wf_job_id is None:
        return None
    from server.services import walkforward as wf
    job = wf.get_job(wf_job_id)
    if not job:
        raise HTTPException(status_code=400, detail=f'walkforward 作业 {wf_job_id} 不存在')
    # 状态值以 walkforward_db 为准（completed / running / failed），不要写 'done'
    if job.get('status') != 'completed':
        raise HTTPException(status_code=400,
                            detail=f'walkforward 作业 {wf_job_id} 尚未完成（{job.get("status")}）')
    verdict = job.get('verdict')
    # 早期作业的判定没有和买入持有比较，也漏算 A 股股息，不能再当作自动下单的凭据
    if verdict == 'PASS' and (job.get('summary') or {}).get('hold_cagr') is None:
        return 'PASS（旧标准，请重跑）'
    return verdict


@router.get('')
def list_all(only_active: bool = False, with_runtime: bool = False):
    """with_runtime=1 时附带**实际生效**的参数/资金/策略版本。

    默认关闭：要读行情表并加载策略类，比纯列表贵。开着的是「运行中」页。
    """
    items = act_db.list_activations(only_active=only_active)
    for it in items:
        # 让前端能直接解释"为什么这个标的不能选自动"，而不是提交后才收到报错
        it['ib_tradable'] = is_ib_tradable(it['ticker'])
    if with_runtime:
        from server.services.activation_runtime import with_runtime as attach
        items = attach(items)
    return {'activations': items}


@router.post('')
def activate(req: ActivateReq):
    """启用或修改策略配置。auto 模式要求 wf_job_id 指向判定为 PASS 的已完成作业。

    **修改运行中的配置会被拒绝（409）**，须先暂停。前端据此区分"填错了"(400)
    与"得先暂停"(409)——后者不是错误而是一步操作顺序。
    """
    verdict = _verdict_of(req.wf_job_id)
    if req.mode == act_db.MODE_AUTO and not is_ib_tradable(req.ticker):
        raise HTTPException(
            status_code=400,
            detail=f'{req.ticker} 是 A 股，无法经 IB 下单，只能选手动模式')
    try:
        row = act_db.upsert_activation(
            strategy_id=req.strategy_id, ticker=req.ticker, mode=req.mode,
            params=req.params, strategy_version=req.strategy_version,
            config_name=req.config_name, config_version=req.config_version,
            wf_job_id=req.wf_job_id, wf_verdict=verdict, backtest_id=req.backtest_id,
            ib_account=req.ib_account, max_order_value=req.max_order_value,
            max_orders_per_day=req.max_orders_per_day, whitelist=req.whitelist,
            holding_shares=req.holding_shares, available_cash=req.available_cash,
            replay_start=req.replay_start)
    except act_db.ActivationLocked as e:
        # 必须排在 ValueError 之前——ActivationLocked 是它的子类。顺序写反会让
        # 409 静默退化成 400，前端就没法给出「先去列表里暂停」这句有用的提示。
        raise HTTPException(status_code=409, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {'ok': True, 'activation': row}


@router.put('/status')
def set_status(req: StatusReq):
    try:
        act_db.set_status(req.strategy_id, req.ticker, req.status)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {'ok': True, 'activation': act_db.get_activation(req.strategy_id, req.ticker)}


@router.delete('')
def deactivate(strategy_id: str, ticker: str):
    act_db.delete_activation(strategy_id, ticker)
    return {'ok': True}


@router.get('/orders')
def list_orders(limit: int = 50, activation_id: Optional[int] = None):
    """自动下单流水（含被风控拒绝的）。被拒绝的也要能看到，
    否则"今天为什么没下单"只能靠翻日志，而日志会滚动丢失。"""
    return {'orders': act_db.recent_orders(limit=limit, activation_id=activation_id)}
