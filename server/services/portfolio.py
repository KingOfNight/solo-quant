from typing import Any, Dict, List

from ib_connect.client import get_client, make_contract
from server.config import IB_CONFIG


def get_account_history(days: int = 90) -> List[Dict[str, Any]]:
    """实盘净值历史（含自峰值回撤）。纯读 app.db 快照，不依赖 IB。"""
    from server.services import snapshots_db
    rows = snapshots_db.query_account_history(days=days)
    peak = None
    out = []
    for r in rows:
        nlv = r['net_liquidation']
        if nlv is not None:
            peak = nlv if peak is None else max(peak, nlv)
        dd = round((nlv - peak) / peak * 100, 2) if (peak and nlv is not None and peak > 0) else 0.0
        out.append({'ts': r['ts'], 'net_liquidation': nlv,
                    'drawdown_pct': dd, 'unrealized_pnl': r['unrealized_pnl']})
    return out


def get_portfolio_snapshot() -> Dict[str, Any]:
    """获取组合快照：账户摘要 + 持仓明细（含计算指标）+ 汇总"""
    client = get_client(host=IB_CONFIG.host, port=IB_CONFIG.port,
                        client_id=IB_CONFIG.client_id)

    # 1. 获取第一个账户
    accounts = client.get_accounts()
    if not accounts:
        raise RuntimeError("未获取到 IB 账户")
    acct_id = accounts[0]  # get_accounts() 返回 List[str]

    # 2. 账户摘要
    summary = client.get_account_summary(acct_id)
    account = {
        "id": acct_id,
        "currency": _extract_currency(summary, "NetLiquidation"),
        "net_liquidation": _extract_value(summary, "NetLiquidation"),
        "total_cash": _extract_value(summary, "TotalCashValue"),
        "available_funds": _extract_value(summary, "AvailableFunds"),
        "buying_power": _extract_value(summary, "BuyingPower"),
        "gross_position_value": _extract_value(summary, "GrossPositionValue"),
        "maint_margin": _extract_value(summary, "MaintMarginReq"),
        "unrealized_pnl": _extract_value(summary, "UnrealizedPnL"),
        "realized_pnl": _extract_value(summary, "RealizedPnL"),
        "excess_liquidity": _extract_value(summary, "ExcessLiquidity"),
        "cushion": _extract_value(summary, "Cushion"),
    }

    # 3. 持仓 + 行情 + 指标计算
    raw_positions = client.get_positions(acct_id)
    positions = _enrich_positions(client, raw_positions)

    # 4. 汇总
    total_market_value = sum(p["market_value"] for p in positions)
    total_unrealized_pnl = sum(p["unrealized_pnl"] for p in positions)

    # 回填 weight_pct
    for p in positions:
        p["weight_pct"] = round(p["market_value"] / total_market_value * 100, 2) if total_market_value else 0

    totals = {
        "total_unrealized_pnl": round(total_unrealized_pnl, 2),
        "total_market_value": round(total_market_value, 2),
        "position_count": len(positions),
    }

    return {"account": account, "positions": positions, "totals": totals}


def _extract_value(summary: Dict, tag: str) -> float:
    """从 IBClient.get_account_summary() 结果中提取数值。
    格式：{Tag: {"value": "123.45", "currency": "USD"}}
    """
    entry = summary.get(tag, {})
    if isinstance(entry, dict):
        try:
            return float(entry.get("value", 0))
        except (TypeError, ValueError):
            return 0.0
    try:
        return float(entry)
    except (TypeError, ValueError):
        return 0.0


def _extract_currency(summary: Dict, tag: str) -> str:
    entry = summary.get(tag, {})
    if isinstance(entry, dict):
        return entry.get("currency", "USD") or "USD"
    return "USD"


def _enrich_positions(client, raw_positions: List[Dict]) -> List[Dict[str, Any]]:
    """为每个持仓获取市价，计算 market_value, unrealized_pnl, pnl_pct。
    IBClient.get_positions() 返回：
      {account, symbol, secType, exchange, conId, position, avgCost}
    市价需要通过 get_market_data() 额外获取。
    """
    positions = []
    for pos in raw_positions:
        qty = float(pos.get("position", 0))
        avg_cost = float(pos.get("avgCost", 0))
        symbol = pos.get("symbol", "")
        con_id = pos.get("conId", 0)

        # 获取市价：优先实时行情，其次用最近一根日线收盘价替代
        # （免订阅账户用历史数据反查，避免 10089 错误）
        mkt_price = 0.0
        contract = make_contract(symbol)
        try:
            md = client.get_market_data(contract, timeout=3)
            for key in ("LAST", "DELAYED_LAST", "CLOSE", "DELAYED_CLOSE"):
                v = md.get(key)
                if v is not None and float(v) > 0:
                    mkt_price = float(v)
                    break
        except Exception:
            pass
        if mkt_price <= 0:
            try:
                df = client.get_historical_bars(contract, duration='2 D', bar_size='1 day', timeout=5)
                if df is not None and not df.empty:
                    mkt_price = float(df.iloc[-1]['close'])
            except Exception:
                pass

        market_value = round(qty * mkt_price, 2)
        cost_basis = qty * avg_cost
        unrealized_pnl = round(market_value - cost_basis, 2)
        pnl_pct = round(unrealized_pnl / cost_basis * 100, 2) if cost_basis != 0 else 0

        positions.append({
            "symbol": symbol,
            "conid": con_id,
            "qty": qty,
            "avg_cost": round(avg_cost, 2),
            "market_price": round(mkt_price, 2),
            "market_value": market_value,
            "unrealized_pnl": unrealized_pnl,
            "pnl_pct": pnl_pct,
            "weight_pct": 0,  # 后续回填
        })
    return positions
