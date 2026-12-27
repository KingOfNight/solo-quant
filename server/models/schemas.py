from typing import Any, Dict, List, Optional, Union

from pydantic import BaseModel, Field


class ParamMeta(BaseModel):
    arg: str
    label: str
    type: str
    ui_type: Optional[str] = None
    min: Optional[float] = None
    max: Optional[float] = None
    default: Union[int, float, bool]
    step: Optional[float] = None


class StrategyMeta(BaseModel):
    id: str
    label: str
    latest_version: Optional[int] = None
    status: Optional[str] = None
    params: List[ParamMeta]


class StrategyVersion(BaseModel):
    version: int
    name: str
    params_schema: List[ParamMeta]
    changelog: str = ''
    status: str = 'active'
    created_at: Optional[str] = None
    script_path: Optional[str] = None


class StrategyDetail(BaseModel):
    strategy_id: str
    versions: List[StrategyVersion]


class ConfigCreate(BaseModel):
    strategy_version: int
    config_name: str
    params: Dict[str, Any]
    note: str = ''


class StrategyConfig(BaseModel):
    config_name: str
    config_version: int
    strategy_version: int
    params: Dict[str, Any]
    note: str = ''
    created_at: Optional[str] = None


class BacktestRequest(BaseModel):
    strategy_id: str
    strategy_version: Optional[int] = None
    ticker: str
    fromdate: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    todate: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    cash: float = Field(default=100000.0, ge=1000, le=10000000)
    commission: float = Field(default=0.001, ge=0, le=0.1)
    params: Dict[str, Any] = Field(default_factory=dict)
    config_name: Optional[str] = None
    config_version: Optional[int] = None


class EquityPoint(BaseModel):
    date: str
    value: float


class TradeSignal(BaseModel):
    entry_date: str
    entry_price: float
    exit_date: str
    exit_price: float
    qty: float
    direction: str
    pnl: float


class BacktestResponse(BaseModel):
    success: bool
    backtest_id: Optional[int] = None
    metrics: Dict[str, str] = Field(default_factory=dict)
    raw_output: str = ""
    error: Optional[str] = None
    equity_curve: List[EquityPoint] = Field(default_factory=list)
    trades: List[TradeSignal] = Field(default_factory=list)


class BacktestJob(BaseModel):
    id: int
    strategy_id: str
    strategy_version: int
    config_name: Optional[str] = None
    config_version: Optional[int] = None
    ticker: str
    fromdate: str
    todate: str
    cash: float
    commission: float
    status: str
    metrics: Dict[str, str] = Field(default_factory=dict)
    error: Optional[str] = None
    created_at: Optional[str] = None
    completed_at: Optional[str] = None
    params_snapshot: Optional[Dict[str, Any]] = None
    raw_output: Optional[str] = None
    equity_curve: List[EquityPoint] = Field(default_factory=list)
    trades: List[TradeSignal] = Field(default_factory=list)


class BacktestCompareItem(BaseModel):
    id: int
    strategy_id: str
    strategy_version: int
    config_name: Optional[str] = None
    params_snapshot: Dict[str, Any]
    ticker: str
    metrics: Dict[str, str] = Field(default_factory=dict)
    status: str


class ScanResult(BaseModel):
    strategy_id: str
    version: int
    action: str


class PriceRecord(BaseModel):
    datetime: str
    open: Optional[float]
    high: Optional[float]
    low: Optional[float]
    close: Optional[float]
    volume: Optional[int]
    buy_volume: Optional[int] = None
    sell_volume: Optional[int] = None


class BatchBacktestRequest(BaseModel):
    requests: List[BacktestRequest] = Field(min_length=1, max_length=20)


class BatchBacktestResponse(BaseModel):
    results: List[BacktestResponse]
    truncated: bool = False


class ErrorResponse(BaseModel):
    error: str
