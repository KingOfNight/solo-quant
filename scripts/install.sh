#!/usr/bin/env bash
# 一键部署：kill 现有 nohup 进程 + 归档旧日志 + 装 LaunchAgent + 拉起服务
set -euo pipefail

SCRIPT_DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" && pwd )"
PROJECT_ROOT="$( cd "${SCRIPT_DIR}/.." && pwd )"
LOG_DIR="${HOME}/Library/Logs/quant"

log() { printf "\033[36m[install]\033[0m %s\n" "$*"; }
ask() { read -rp "$1 [y/N] " ans; [[ "${ans:-N}" =~ ^[Yy]$ ]]; }

log "==== 1) 检查现有 nohup 进程 ===="
PIDS_OLD="$(pgrep -f 'crawler/core/scheduler.py' || true)"
PIDS_UV="$(pgrep -f 'uvicorn server.main:app' || true)"

if [[ -n "${PIDS_OLD}${PIDS_UV}" ]]; then
    echo "现有进程："
    [[ -n "${PIDS_OLD}" ]] && ps -p ${PIDS_OLD} -o pid,etime,command 2>/dev/null || true
    [[ -n "${PIDS_UV}"  ]] && ps -p ${PIDS_UV}  -o pid,etime,command 2>/dev/null || true
    if ask "是否 kill 上述进程并切换到 LaunchAgent？"; then
        [[ -n "${PIDS_OLD}" ]] && kill ${PIDS_OLD} || true
        [[ -n "${PIDS_UV}"  ]] && kill ${PIDS_UV}  || true
        log "已发出 SIGTERM"
        sleep 2
    else
        log "用户取消，退出"
        exit 1
    fi
fi

log "==== 2) 创建日志目录 ===="
mkdir -p "${LOG_DIR}"
log "${LOG_DIR}"

log "==== 3) 归档旧日志 ===="
for old in /private/tmp/quant_scheduler*.log /private/tmp/quant_*.log; do
    if [[ -f "${old}" ]]; then
        ts="$(date +%Y%m%d_%H%M%S)"
        dst="${LOG_DIR}/$(basename "${old}").archive_${ts}"
        cp "${old}" "${dst}"
        log "归档 ${old} → ${dst}"
    fi
done

log "==== 4) 构建前端 (如需) ===="
if [[ -d "${PROJECT_ROOT}/web/dist" ]]; then
    log "web/dist 已存在，跳过构建（要重建运行：./scripts/quant.sh build）"
else
    log "web/dist 不存在，执行 npm run build…"
    (cd "${PROJECT_ROOT}/web" && npm run build)
fi

log "==== 5) 安装 LaunchAgent ===="
"${SCRIPT_DIR}/quant.sh" install

log "==== 6) 启动服务 ===="
"${SCRIPT_DIR}/quant.sh" start

echo
log "==== 完成 ===="
echo
log "建议下一步（手动）："
log "  1) 防睡眠：sudo pmset -a sleep 0 disksleep 0"
log "  2) 防火墙：系统设置 → 网络 → 防火墙 → 确认未屏蔽 python"
log "  3) 部署到 Mac mini 后改主机名：sudo scutil --set LocalHostName mac-mini"
log "  4) 测试：在另一台设备访问 http://\$(scutil --get LocalHostName).local:8000"
