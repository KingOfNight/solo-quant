"""策略管理路由：策略 CRUD、参数配置、回测历史。"""

import json
from typing import List, Optional

from fastapi import APIRouter, HTTPException

from server.config import PROJECT_ROOT
from server.models.schemas import (
    BacktestCompareItem, BacktestJob, BacktestRequest, BacktestResponse,
    BatchBacktestRequest, BatchBacktestResponse, ConfigCreate, EquityPoint,
    ParamMeta, ScanResult, StrategyConfig, StrategyDetail,
    StrategyMeta, StrategyVersion,
)
from server.services.strategy_db import (
    create_backtest_job, create_config, delete_backtest_job, delete_backtest_jobs,
    get_backtest_compare, get_backtest_detail,
    get_backtest_equity, get_backtest_history, get_configs, get_config_history,
    get_strategies, get_strategy_detail, get_strategy_version, update_backtest_job,
    upsert_strategy, validate_params,
)
from server.services.strategy_scanner import scan_strategies

router = APIRouter()


# ── 策略列表与详情 ───────────────────────────────────────

@router.get("/strategies", response_model=List[StrategyMeta])
def list_strategies():
    rows = get_strategies()
    result = []
    for r in rows:
        params = [ParamMeta(**p) for p in r['params_schema']]
        result.append(StrategyMeta(
            id=r['strategy_id'],
            label=r['name'],
            latest_version=r['version'],
            status=r['status'],
            params=params,
        ))
    return result


@router.get("/strategies/{strategy_id}", response_model=StrategyDetail)
def get_strategy(strategy_id: str):
    versions = get_strategy_detail(strategy_id)
    if not versions:
        raise HTTPException(status_code=404, detail=f"策略不存在: {strategy_id}")
    return StrategyDetail(
        strategy_id=strategy_id,
        versions=[
            StrategyVersion(
                version=v['version'], name=v['name'],
                params_schema=[ParamMeta(**p) for p in v['params_schema']],
                changelog=v['changelog'], status=v['status'], created_at=v['created_at'],
                script_path=v['script_path'],
            )
            for v in versions
        ],
    )


# ── 策略扫描注册 ─────────────────────────────────────────

@router.post("/strategies/scan", response_model=List[ScanResult])
def scan_and_register():
    import os
    strategies = scan_strategies(
        os.path.join("em-backtrader", "backtests"),
        project_root=PROJECT_ROOT,
    )
    results = []
    for s in strategies:
        r = upsert_strategy(
            strategy_id=s.strategy_id,
            name=s.name,
            script_path=s.script_path,
            params_schema=s.params_schema,
        )
        results.append(ScanResult(**r))
    return results


# ── 参数配置 ─────────────────────────────────────────────

@router.get("/strategies/{strategy_id}/configs", response_model=List[StrategyConfig])
def list_configs(strategy_id: str):
    return [StrategyConfig(**c) for c in get_configs(strategy_id)]


@router.post("/strategies/{strategy_id}/configs", response_model=StrategyConfig, status_code=201)
def save_config(strategy_id: str, body: ConfigCreate):
    # 校验策略版本存在
    sv = get_strategy_version(strategy_id, body.strategy_version)
    if not sv:
        raise HTTPException(status_code=400, detail=f"策略版本不存在: {strategy_id} v{body.strategy_version}")

    # 校验参数
    error = validate_params(body.params, sv['params_schema'])
    if error:
        raise HTTPException(status_code=400, detail=error)

    result = create_config(
        strategy_id=strategy_id,
        strategy_version=body.strategy_version,
        config_name=body.config_name,
        params=body.params,
        note=body.note,
    )
    return StrategyConfig(**result)


@router.get("/strategies/{strategy_id}/configs/{config_name}/history",
            response_model=List[StrategyConfig])
def config_history(strategy_id: str, config_name: str):
    return [StrategyConfig(**c) for c in get_config_history(strategy_id, config_name)]


# ── 回测 ─────────────────────────────────────────────────

def _run_single_backtest(req: BacktestRequest) -> BacktestResponse:
    """执行单次回测，返回 BacktestResponse。供 execute_backtest 和 batch 端点复用。"""
    import os
    import subprocess
    from server.config import PYTHON_PATH

    # 确定策略版本
    if req.strategy_version:
        sv = get_strategy_version(req.strategy_id, req.strategy_version)
    else:
        versions = get_strategy_detail(req.strategy_id)
        sv = next((v for v in versions if v['status'] == 'active'), None) if versions else None

    if not sv:
        return BacktestResponse(success=False, error=f"未找到策略: {req.strategy_id}")

    # 校验参数
    error = validate_params(req.params, sv['params_schema'])
    if error:
        return BacktestResponse(success=False, error=error)

    # 创建回测记录
    job_id = create_backtest_job(
        strategy_id=req.strategy_id,
        strategy_version=sv['version'],
        ticker=req.ticker,
        fromdate=req.fromdate,
        todate=req.todate,
        cash=req.cash,
        commission=req.commission,
        params_snapshot=req.params,
        config_name=req.config_name,
        config_version=req.config_version,
    )

    # 构建 subprocess 参数
    cli_params = {}
    for p in sv['params_schema']:
        arg_name = f'--{p["arg"]}'
        cli_params[arg_name] = req.params.get(p['arg'], p['default'])

    try:
        script_path = os.path.join(PROJECT_ROOT, sv['script_path'])
        cmd = [
            PYTHON_PATH, script_path,
            '--ticker', req.ticker,
            '--cash', str(req.cash),
            '--commission', str(req.commission),
            '--fromdate', req.fromdate,
            '--todate', req.todate,
            '--plot', 'False',
        ]
        for arg, val in cli_params.items():
            cmd.extend([arg, str(val)])

        result = subprocess.run(
            cmd, capture_output=True, text=True,
            cwd=os.path.join(PROJECT_ROOT, 'em-backtrader'),
            timeout=120,
        )

        output = result.stdout + result.stderr
        metrics = {}
        equity_curve = []
        trades = []
        for line in output.splitlines():
            if line.startswith('EQUITY_JSON:'):
                try:
                    equity_curve = json.loads(line[len('EQUITY_JSON:'):])
                except json.JSONDecodeError:
                    pass
                continue
            if line.startswith('TRADES_JSON:'):
                try:
                    trades = json.loads(line[len('TRADES_JSON:'):])
                except json.JSONDecodeError:
                    pass
                continue
            for key in ["起始资金", "最终资金", "总收益率", "年化夏普比率", "最大回撤",
                        "总交易次数", "盈利交易次数", "亏损交易次数"]:
                if key in line and ":" in line:
                    metrics[key] = line.split(":", 1)[-1].strip()

        success = bool(metrics)
        update_backtest_job(job_id, success=success, metrics=metrics,
                            raw_output=output, equity_curve=equity_curve,
                            trades=trades)

        if not success:
            return BacktestResponse(
                success=False, backtest_id=job_id,
                error="回测未产生绩效数据，请检查数据文件是否存在", raw_output=output,
            )
        return BacktestResponse(success=True, backtest_id=job_id, metrics=metrics,
                                raw_output=output, equity_curve=equity_curve,
                                trades=trades)

    except subprocess.TimeoutExpired:
        update_backtest_job(job_id, success=False, error="回测超时（120秒）")
        return BacktestResponse(success=False, backtest_id=job_id,
                                error="回测执行超时，请缩短日期范围或简化策略")
    except Exception as e:
        update_backtest_job(job_id, success=False, error=str(e))
        return BacktestResponse(success=False, backtest_id=job_id,
                                error=f"回测执行失败: {e}")


@router.post("/backtest", response_model=BacktestResponse)
def execute_backtest(req: BacktestRequest):
    resp = _run_single_backtest(req)
    if not resp.success and not resp.backtest_id:
        raise HTTPException(status_code=400, detail=resp.error)
    return resp


@router.post("/backtest/batch", response_model=BatchBacktestResponse)
def execute_batch_backtest(body: BatchBacktestRequest):
    import time
    start_time = time.monotonic()
    results = []
    truncated = False

    for req in body.requests:
        if time.monotonic() - start_time > 600:
            truncated = True
            break
        results.append(_run_single_backtest(req))

    return BatchBacktestResponse(results=results, truncated=truncated)


# ── 回测历史 ─────────────────────────────────────────────

@router.get("/backtest/history", response_model=List[BacktestJob])
def backtest_history(strategy_id: Optional[str] = None, ticker: Optional[str] = None):
    return [BacktestJob(**r) for r in get_backtest_history(strategy_id=strategy_id, ticker=ticker)]


@router.get("/backtest/compare", response_model=List[BacktestCompareItem])
def backtest_compare(ids: str):
    id_list = [int(i.strip()) for i in ids.split(',') if i.strip()]
    return [BacktestCompareItem(**r) for r in get_backtest_compare(id_list)]


@router.get("/backtest/{job_id}/equity", response_model=List[EquityPoint])
def backtest_equity(job_id: int):
    result = get_backtest_equity(job_id)
    if result is None:
        raise HTTPException(status_code=404, detail=f"回测记录不存在: {job_id}")
    return [EquityPoint(**p) for p in result]


@router.get("/backtest/{job_id}", response_model=BacktestJob)
def backtest_detail(job_id: int):
    result = get_backtest_detail(job_id)
    if not result:
        raise HTTPException(status_code=404, detail=f"回测记录不存在: {job_id}")
    return BacktestJob(**result)


@router.delete("/backtest/batch")
def delete_batch_backtest(body: dict):
    ids = body.get("ids", [])
    if not ids:
        raise HTTPException(status_code=400, detail="ids 不能为空")
    count = delete_backtest_jobs(ids)
    return {"deleted": count}


@router.delete("/backtest/{job_id}")
def delete_backtest(job_id: int):
    if not delete_backtest_job(job_id):
        raise HTTPException(status_code=404, detail=f"回测记录不存在: {job_id}")
    return {"deleted": 1}
