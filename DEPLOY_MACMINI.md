# Mac mini 部署手册

目标：把量化平台部署到 Mac mini，实现
1. 数据脚本常驻 + 定时下载（LaunchAgent）
2. Web 看策略 / 调参 / 回测（FastAPI + React，端口 8000）
3. **从任何地方访问，零公网暴露**（Tailscale）
4. 美股 IB Paper 自动交易 + 成交时 Telegram 通知；A 股信号推 Telegram（手动下单）

下面命令在 **Mac mini** 上执行（除非注明）。假设用户名为 `$(whoami)`，已知与 MacBook 可能不同——脚本已做路径自适应，无需手改 plist。

---

## 1. Tailscale（远程访问，零公网暴露）

```bash
# Mac mini 安装
brew install --cask tailscale     # 或从 App Store 装 Tailscale
open -a Tailscale                 # 登录同一个账号（与手机/笔记本同一 tailnet）

# 开启 MagicDNS（在 https://login.tailscale.com/admin/dns）后，
# Mac mini 会有一个稳定主机名，如 mac-mini.<tailnet>.ts.net
```

在你的**手机 / 笔记本**上同样装 Tailscale 并登录同一账号。之后从任何网络访问：

```
http://mac-mini.<tailnet>.ts.net:8000
```

- 全程端到端加密，不开任何公网端口、不做端口转发
- 设备不在 tailnet 内则完全访问不到 → 等同私网
- 服务默认只监听 `127.0.0.1`：像上面这样直连 `:8000`，要先
  `QUANT_BIND_HOST=0.0.0.0 ./scripts/quant.sh install`；用下面 1.1 的 Tailscale Serve 则不必改监听地址（推荐）

### 1.1 （推荐）用 Tailscale Serve 暴露为 HTTPS

直接 `:8000` 是明文 HTTP（链路已被 WireGuard 加密，但浏览器无锁标、无法用安全 cookie/PWA）。
用 `tailscale serve` 在 tailnet 内套一层自动 HTTPS（Let's Encrypt 证书），得到干净的 443 域名：

```bash
# 前置：管理台 DNS 页开启 MagicDNS 与 HTTPS Certificates
tailscale serve --bg 8000          # https://<mini>.<tailnet>.ts.net → 127.0.0.1:8000
tailscale serve status             # 查看当前代理
# tailscale serve --https=443 off  # 需要时关闭
```

之后浏览器访问（仍**仅限 tailnet 内**设备，不公网暴露）：

```
https://mac-mini.<tailnet>.ts.net
```

- 前端 API 用相对路径（`baseURL: '/api'`），换 HTTP↔HTTPS、换域名都**无需改代码或重新构建**
- 证书 90 天自动续期；首次访问会触发签发，可能慢几秒（属正常）
- 鉴权不变：`QUANT_API_TOKEN` 仍校验所有 `/api/*`
- ⚠️ Tailscale App 需**开机自启**（GUI 版为登录项），否则重启后 Serve 不恢复

> 备选：若要在浏览器免装客户端访问，可加 Tailscale Funnel（会有公网入口，需谨慎）。默认不开。

---

## 2. 代码 + Python 环境

```bash
# 克隆（或 rsync 过去）
git clone <你的仓库地址> ~/quant
cd ~/quant

# conda 环境（与 MacBook 同名 quant，便于一致）
conda create -n quant python=3.9 -y
conda activate quant

# 依赖（版本已钉死，见 requirements.txt）
pip install -r requirements.txt
```

---

## 3. 密钥与配置（不在 git 里，需手动放）

```bash
# Telegram 通知配置：从 MacBook 拷贝 config.json（含 bot_token / chat_id）
#   MacBook 上执行：
#   scp ~/quant/config.json mac-mini.<tailnet>.ts.net:~/quant/config.json
# 或在 Mac mini 上新建 ~/quant/config.json：
cat > ~/quant/config.json <<'EOF'
{
  "telegram": { "bot_token": "<你的 token>", "chat_id": "<你的 chat_id>" }
}
EOF
```

> **web API token 无需手动设**：`quant.sh install` 会自动生成一个新 token 写入 `scripts/.quant_token`（已 gitignore）并注入 plist。Mac mini 拿到的是全新 token，不复用 MacBook 的。

---

## 4. 构建前端

```bash
cd ~/quant/web
npm install
npm run build        # 产出 web/dist，被 FastAPI StaticFiles 直接挑用
```

---

## 5. 安装并启动服务（LaunchAgent）

```bash
cd ~/quant
conda activate quant            # 确保 quant.sh 能探测到正确的 python

./scripts/quant.sh install      # 渲染 plist：自动填入本机 python/项目路径/日志路径/token
./scripts/quant.sh start        # 加载 + 启动 scheduler 与 uvicorn
./scripts/quant.sh status       # 确认两个服务 loaded=yes 有 pid
```

`install` 会打印探测到的 `python = ...`，确认它指向 `~/.../envs/quant/bin/python` 而不是系统自带的。
若探测错，用 `QUANT_PYTHON=/路径/python ./scripts/quant.sh install` 覆盖。

`install`/`start` 覆盖全部 `SERVICES`：`scheduler`、`uvicorn`、`backup`、`cn_intraday`、
`health`（每日 20:00 数据健康检查 → Telegram 告警）、`snapshot`（美股盘中定时采集实盘净值快照）。

> **snapshot 服务前置**：需 **TWS / IB Gateway 在美股时段在线** 且 **Mac 保持唤醒**（见 §6 pmset），
> 否则调度时刻采集失败会发 Telegram 告警。计划时刻为本机 CST 时区（22:00~05:10，覆盖美股常规时段）。
> 首次可手动验证：`./scripts/quant.sh` 相关或直接 `python scripts/snapshot_account.py`（TWS 在线时会落一条快照）。

---

## 6. 系统设置（常驻关键）

```bash
# 防睡眠：合盖/闲置也不休眠，否则定时任务停摆
sudo pmset -a sleep 0 disksleep 0 displaysleep 10

# 开机自动登录（系统设置 → 用户与群组 → 自动登录）—— LaunchAgent 是 gui 域，需登录态
# 防火墙：系统设置 → 网络 → 防火墙，确认未屏蔽 python（或直接关防火墙，反正只在 tailnet）
```

---

## 7. 验证

```bash
# 本机
curl -s http://localhost:8000/ | head -c 200

# 数据调度日志（确认 15:30 A 股信号 / 18:00 日线 注册成功）
./scripts/quant.sh logs scheduler

# 手动触发一次 A 股信号，确认 Telegram 能收到
conda activate quant
python crawler/core/scheduler.py --once --task signals
```

从手机/笔记本（在 tailnet 内）打开 §1 里的地址。首次用邀请码注册账号
（邀请码在 `quant.sh install` 时打印，也存于 `scripts/.quant_invite`），之后用账号密码登录。

---

## 8. 美股 IB Paper 自动交易（可选，第二阶段）

前提：Mac mini 上装 **IB Gateway 或 TWS**，登录 **Paper 账户**，API 端口 **7497**，
设置里勾选 "Enable ActiveX and Socket Clients"，信任 127.0.0.1。

```bash
conda activate quant
# 以 Paper 账户跑实盘引擎（EMA+RSI 策略示例；成交后自动推 Telegram）
python ib_connect/live_trader.py --ticker AAPL --acct <Paper账户ID> \
    --qty 10 --interval 60 --account paper
```

- 成交通知已在 `IBClient.execDetails` 接好 → 任何 IB 成交自动推 Telegram，无需额外配置
- 验证无误后，要常驻可仿照 `scripts/com.quant.*.plist` 再加一个 LaunchAgent
- **切实盘**（真钱）：换 `--account live`（端口 7496），务必先在 Paper 充分验证

> 注意：A 股（工行/招行）**无法通过 IB 下单**，维持"15:30 Telegram 推信号 + 你手动在券商执行"。

---

## 常用运维

```bash
./scripts/quant.sh status            # 状态
./scripts/quant.sh restart           # 改代码后重启（加载新逻辑）
./scripts/quant.sh logs all          # 实时日志
QUANT_API_TOKEN=$(openssl rand -hex 24) ./scripts/quant.sh install && ./scripts/quant.sh restart  # 轮换 token
```

## 安全备注

- web API token 与邀请码由 `quant.sh install` 生成，只落在本机（`scripts/.quant_token`、
  `scripts/.quant_invite` 和已安装的 plist，均不入库）；仓库里的 plist 模板只有占位符。
  怀疑泄露时用上面的命令轮换。
- 所有访问限定在 tailnet 内，不开公网端口；token 是第二层防护。

### 实盘 / IB Gateway 加固（自动连实盘账户，重点）

按"即使被攻破也别丢钱"优先级：

1. **Gateway 设为 Read-Only API**（最高杠杆）：本平台实盘只做净值追踪、不下单（自动交易策略经 walk-forward 已判 FAIL）。
   Gateway → Configure → Settings → API → Settings → 勾 **Read-Only API**。之后即使 socket/会话被攻破也无法交易/转账。
2. **只允许本机连 API**：同页勾 **Allow connections from localhost only**（或 Trusted IPs 只留 127.0.0.1）。
   不勾时其他机器可以连到 Gateway 的 API 端口（如 `*:4001`）；限定本机后 tailnet 上他人无法直连你的 IB。
3. **第二个受限 IB 用户名**给自动化：IB 官网 Users & Access Rights 加一个只读、无资金/取款权限的用户，
   自动化（Gateway/IBC）用它登录，主用户名留手机 + 2FA。凭据泄露也动不了钱，且不与手机会话互踢。
4. **取款银行白名单**：IB 账户设置里限定资金只能转去你自己的银行——纵深防御。
5. **IBC 凭据**（若上自动登录）：`config.ini` 存账密 → `chmod 600`、放仓库外、**永不 commit**；
   IBC 只是混淆非加密，靠 FileVault（务必开）兜底；填第二只读用户的凭据以缩小影响面。
   注意 launchd gui 域需开机自动登录，会绕过 FileVault 开机密码——物理安全的机器可接受。

### Web 暴露收敛

- uvicorn 默认只绑 `127.0.0.1`，:8000 不会裸露在局域网。远程访问用 Tailscale Serve：
  `tailscale serve --bg 8000`（把 tailnet HTTPS 代理到本机 :8000），攻击面只到 tailnet。
- 确实需要局域网直连时才改绑定：`QUANT_BIND_HOST=0.0.0.0 ./scripts/quant.sh install && ./scripts/quant.sh restart`
  （有鉴权，但同一局域网内的设备都能连到）。

### 数据与备份

- `server/app.db` 含真实账户净值/持仓等**金融隐私**：已 gitignore + FileVault 加密；`backup_db.sh` 已纳入其备份。
  若把 `QUANT_BACKUP_DIR` 指向云同步做异地备份，务必确保该目录端到端加密。
- **看门狗**：`com.quant.ibwatch` 每 30 分钟（美股时段）检查 Gateway 端口，掉线/恢复 Telegram 告警；
  `com.quant.snapshot` 采集失败也会报 IB 不可达。

### 今天就能做的两件零成本项
1. Gateway 勾 **Read-Only API**　2. 勾 **localhost only** —— 消掉"自动连实盘"的绝大部分风险。
