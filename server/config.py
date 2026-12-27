import os
import sys

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# CORS
CORS_ORIGINS = [
    "http://localhost:5173",
]

# IB Gateway (TWS API socket) — 从 ib_connect/config.json 读取
# 服务进程切换 paper/live 的方式：
#   export IB_ACCOUNT=live && uvicorn server.main:app
# 或改 ib_connect/config.json 的 active 字段
from ib_connect.config import load_ib_config  # noqa: E402
IB_CONFIG = load_ib_config()
IB_GATEWAY_HOST = IB_CONFIG.host
IB_GATEWAY_PORT = IB_CONFIG.port
IB_CLIENT_ID = IB_CONFIG.client_id

# 跑回测子进程用的 Python 解释器：默认与运行 server 的是同一个，可用环境变量覆盖
PYTHON_PATH = os.getenv("PYTHON_PATH", sys.executable)

# Web 鉴权：QUANT_API_TOKEN 是直连 token（向后兼容）。
# 未设置时（本机开发）鉴权关闭。
API_TOKEN = os.environ.get("QUANT_API_TOKEN", "").strip()

# 注册邀请码：独立的短码（QUANT_INVITE_CODE），便于手输；
# 未单独设置时回退用 API_TOKEN（向后兼容）。为空则注册不需邀请码（开发）。
INVITE_CODE = os.environ.get("QUANT_INVITE_CODE", "").strip() or API_TOKEN

# 策略注册与回测统一走 strategy_scanner 扫描 + strategy_db（strategy_definitions 表），
# 见 server/routers/strategy_mgmt.py。旧的手工 STRATEGIES 注册表及配套的
# routers/strategies.py、services/backtest.py 已删除（双注册表曾导致 strategy_id 混淆）。
