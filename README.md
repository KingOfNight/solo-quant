# solo-quant — 个人量化研究与交易平台

一套自用的量化平台：采集行情、回测策略、做 walk-forward 检验、在网页上看结果，
把交易信号推到 Telegram，并可经 Interactive Brokers（IB）在风控闸门后自动下单。

> **English summary.** A personal quant research and trading platform: market-data
> collection (yfinance / Interactive Brokers / akshare), backtesting on backtrader with
> anchored walk-forward validation, a FastAPI + React web UI, Telegram signal alerts, and
> guarded order execution through Interactive Brokers. Code comments and docs are in Chinese.
> Not financial advice — use at your own risk.

---

## ⚠️ 免责声明

- 本项目是个人研究与学习用的代码，按"现状"提供，**不附带任何明示或默示的担保**。
- **不构成投资建议。** 内置策略只是研究样本，历史回测不代表未来收益；其中多数择时策略
  在本仓库自己的检验里并没有跑赢买入持有（见
  [`em-backtrader/strategies/allocation.py`](em-backtrader/strategies/allocation.py) 开头的说明）。
- 本项目**可以连接真实券商账户并自动下单**。由此产生的任何亏损由使用者自行承担。
  接入实盘前请先在模拟盘充分验证，并照 [连接 Interactive Brokers](#连接-interactive-brokers) 一节做好安全设置。
- 仓库不含任何行情数据。各数据源有各自的使用条款，是否合规由使用者自己负责，见[数据源与条款](#数据源与条款)。

---

## 功能

| 模块 | 做什么 |
|------|--------|
| **数据采集** | 美股日线/分钟线（yfinance 为主、IB 为备）、A 股日线/分钟线与分红（akshare）、波动率指数与 CNN Fear & Greed、Alpaca 新闻（可选）。SQLite 存储，每日增量更新 |
| **数据质量** | 新鲜度与缺口检查、抽样与外部源对账、错数据的检测与修复脚本，异常经 Telegram 告警 |
| **回测** | 基于 backtrader。策略用 `@strategy` 装饰器声明参数，自动得到命令行入口和网页上的参数表单 |
| **Walk-forward** | 按自然年滚动的样本外检验，给出 PASS / WARN / FAIL；PASS 必须同时跑赢同期买入持有 |
| **Web UI** | FastAPI + React：行情浏览、策略与参数管理、回测与历史对比、已启用策略的运行状态、实盘账户。账号密码登录 |
| **信号推送** | 收盘后计算信号推到 Telegram（A 股固定配比再平衡、均值回归、深跌网格），由人手动下单 |
| **IB 实盘** | 查账户/持仓/成交、盘中净值快照与回撤告警；已启用的策略可选"只提醒"或"自动下单"，自动下单必经风控闸门 |
| **运维** | macOS launchd 常驻、数据库备份、IB Gateway 看门狗、同机多实例 |

---

## 目录结构

```
crawler/                数据采集
  common/                 标的清单（stocks.py 美股、cn_stocks.py A 股、indices.py 指数）
  core/                   scheduler.py 调度入口；信号任务；数据健康与对账
  db/                     SQLite 数据层（行情库 quant.db，自动生成）
  sources/                yfinance / IB / akshare / Alpaca / CNN 适配器
em-backtrader/          回测
  framework.py            @strategy 装饰器、Param、命令行入口
  strategies/             纯策略逻辑，回测与实盘信号共用
  backtests/              backtrader 适配层，每个文件可直接运行
  walkforward.py          walk-forward 引擎
  live_signal.py          从回测策略取"最后一根 K 线上的下单意图"
ib_connect/             IB TWS API 接入
  config.json / config.py 模拟盘、实盘的连接配置
  client.py               基于官方 ibapi 的客户端
  risk.py / executor.py   风控闸门与下单执行
server/                 FastAPI 后端（routers / services / models）
web/                    React + TypeScript + Vite 前端
ml/                     LightGBM 涨跌预测实验（未接入主流程）
scripts/                launchd 服务模板、quant.sh 管理脚本、信号与运维脚本
tests/                  平台测试
```

---

## 快速开始

### 1. 安装

需要 Python 3.9（依赖版本按 3.9 钉死）和 Node.js 20.19 以上。

```bash
git clone https://github.com/KingOfNight/solo-quant.git
cd solo-quant

conda create -n quant python=3.9 -y && conda activate quant
pip install -r requirements.txt

cd web && npm install && cd ..
```

`ibapi` 是 IB 的专有软件（见[许可证](#许可证)），上面的命令会从 PyPI 装一个版本；
也可以按 IB 官方文档自行安装与 Gateway 匹配的版本。不用 IB 时不影响其他功能。

### 2. 下载行情

```bash
# 只用 yfinance，不需要 IB
python crawler/core/scheduler.py --once --source yfinance

# 5 分钟线
python crawler/core/scheduler.py --once --interval 5m

# 用 IB 回补长历史日线（Gateway 或 TWS 必须在线）
python crawler/core/scheduler.py --once --source ib --start 2006-01-01

# A 股数据 + 信号（配置了 Telegram 才会推送）
python crawler/core/scheduler.py --once --task signals
```

常用参数：`--source {auto,yfinance,ib}`（默认 `auto`：yfinance 为主、IB 为备）、
`--interval {1d,1h,30m,15m,5m,1m}`、`--start` / `--end`、`--task`（见 `--help`）。
不带 `--once` 则进入常驻调度。标的清单在 `crawler/common/` 下修改。

### 3. 启动网页

```bash
# 终端 1：后端 http://localhost:8000（接口文档在 /docs）
python -m uvicorn server.main:app --reload

# 终端 2：前端 http://localhost:5173
cd web && npm run dev
```

打开 `http://localhost:5173`，先注册一个账号再登录。本机开发时没有设置
`QUANT_API_TOKEN`，接口不校验 token，注册页的邀请码随便填即可。

也可以 `cd web && npm run build`，之后后端会直接托管构建产物，只需访问 `http://localhost:8000`。

### 4. 命令行回测

```bash
python em-backtrader/backtests/crude_oil_strategy.py \
  --ticker AAPL --fromdate 2015-01-01 --todate 2024-12-31 --plot False
```

每个策略的参数都能用 `--参数名` 覆盖，见 `--help`。默认 `--plot True` 会画 K 线图，
需要另外安装 matplotlib。

### 5. 测试

```bash
pytest tests/ -q
```

---

## 配置

所有密钥都放在不入库的本地文件或环境变量里。

| 配置 | 位置 | 说明 |
|------|------|------|
| Telegram 通知 | 仓库根 `config.json` | 从 [`config.example.json`](config.example.json) 复制后填写。不配置则静默跳过推送 |
| IB 连接 | [`ib_connect/config.json`](ib_connect/config.json) | 模拟盘、实盘的地址与端口，`active` 是默认账户 |
| Web 鉴权 | 环境变量 `QUANT_API_TOKEN`、`QUANT_INVITE_CODE` | 不设则鉴权关闭，只适合本机开发。用 `scripts/quant.sh install` 部署时会自动生成 |
| 新闻 | 环境变量 `ALPACA_API_KEY_ID`、`ALPACA_API_SECRET` | 可选 |

---

## 连接 Interactive Brokers

1. 启动 IB Gateway 或 TWS 并登录，在 API 设置里启用 socket 客户端。
2. 默认连接的是**模拟盘**（`ib_connect/config.json` 里 `"active": "paper"`，IB Gateway 模拟盘端口 4002）。
   用 TWS 的话把端口改成 7497（模拟）/ 7496（实盘），或在命令行用 `--ib-port` 指定。
3. 要连实盘必须显式指定：设环境变量 `IB_ACCOUNT=live`，或命令行 `--account live`，
   或把 `active` 改成 `live`。

连实盘之前建议先做这几件事，详见 [`DEPLOY_MACMINI.md`](DEPLOY_MACMINI.md) 的"安全备注"：

- 只做净值追踪、不需要下单时，把 Gateway 设成 **Read-Only API**；
- 勾选 **Allow connections from localhost only**；
- 给自动化单独开一个权限受限的 IB 用户名。

### 自动下单与风控

在网页上启用策略时要选"只提醒"或"自动下单"。自动下单的订单经
[`ib_connect/executor.py`](ib_connect/executor.py) 发出，并先过
[`ib_connect/risk.py`](ib_connect/risk.py) 的四道闸门：标的白名单、只允许限价单、
单笔金额上限、每日笔数上限。A 股无法经 IB 下单，只推送提醒。

下面两个命令行工具是独立的，**直接向 IB 下单，不经过上述风控闸门**：

```bash
# 双 EMA + RSI 实盘引擎示例：出信号即下单
python ib_connect/live_trader.py --ticker USO --acct <账户号> --qty 100

# Covered Call 扫描：默认只打印计划，加 --execute 才下单
python ib_connect/covered_call_runner.py --acct <账户号> --symbols IONQ
```

---

## 内置策略

| 策略 | 文件 | 说明 |
|------|------|------|
| 固定配比·再平衡 | `strategies/allocation.py` | 两只银行股、国债 ETF、黄金 ETF 按固定比例持有，偏离超过 5 个百分点才调回 |
| 均值回归 | `strategies/mean_reversion.py` | 布林带下轨 + RSI 超卖入场 |
| 深跌网格 | `strategies/deep_grid.py` | 每跌一档补仓、每涨一档卖出 |
| 股息估值择仓 | `strategies/dividend_value.py` | 底仓常年持有，按波动率调节其余仓位 |
| 双 EMA + RSI | `strategies/crude_oil.py` | 趋势跟随 |
| SMA / 动量 | `strategies/sma.py`、`momentum.py` | 入门示例 |
| ORB 日内突破 | `strategies/orb_intraday.py` | 开盘区间突破，带情绪过滤 |
| 量子波动突破 | `strategies/quantum_volatility.py` | 已被 walk-forward 证伪，留作反例 |
| Covered Call | `strategies/covered_call.py` | 期权合约选择逻辑 |

新增策略：在 `em-backtrader/strategies/` 写纯逻辑，在 `em-backtrader/backtests/` 加一个用
`@strategy` 装饰的适配类，后端启动时会自动扫描并登记。

---

## 常驻部署（macOS）

`scripts/quant.sh` 用 launchd 管理调度器、Web 服务、备份、健康检查等：

```bash
./scripts/quant.sh install    # 生成 LaunchAgent，自动填入本机路径并生成 token 与邀请码
./scripts/quant.sh start
./scripts/quant.sh status
./scripts/quant.sh logs
```

服务默认只监听 `127.0.0.1`。完整步骤（远程访问、防睡眠、安全加固）见
[`DEPLOY_MACMINI.md`](DEPLOY_MACMINI.md)；同一台机器跑多套实例见 [`scripts/instance.env.example`](scripts/instance.env.example)。

---

## 数据源与条款

| 数据源 | 用途 | 备注 |
|--------|------|------|
| Yahoo Finance（经 yfinance） | 美股行情、指数 | Yahoo 的条款限个人使用 |
| Interactive Brokers | 历史行情、账户与下单 | 行情受 IB 订阅与条款约束，不得再分发 |
| akshare（东方财富、新浪等） | A 股行情与分红 | 上游为公开网站接口，可能随时变动 |
| Alpaca | 新闻 | 需自备密钥 |
| CNN Fear & Greed | 情绪指标 | 非官方接口 |

---

## 许可证

本项目自身的代码以 [MIT 许可证](LICENSE) 发布。

- 回测部分依赖 [backtrader](https://github.com/mementum/backtrader)（GPLv3+）。把本项目与 backtrader 合在一起再分发时，需要遵守 GPL 的条款。
- `ibapi` 是 Interactive Brokers 的专有软件，按 IB 自己的许可（非商用许可或商用许可）使用，
  不随本仓库分发。
