#!/usr/bin/env bash
# Quant 平台 launchd 控制脚本。
# 用法：
#   ./scripts/quant.sh install        # 安装两个 LaunchAgent（首次部署）
#   ./scripts/quant.sh start          # 加载 + 启动
#   ./scripts/quant.sh stop           # 停止 + 卸载
#   ./scripts/quant.sh restart        # 重启（kickstart -k）
#   ./scripts/quant.sh status         # 查看运行状态
#   ./scripts/quant.sh logs [name]    # tail 日志（name=scheduler|uvicorn|backup|cn_intraday|all，默认 all）
#   ./scripts/quant.sh build          # 重新构建前端 web/dist
#   ./scripts/quant.sh uninstall      # 彻底卸载 LaunchAgent
set -euo pipefail

# ─── 路径常量 ───
SCRIPT_DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" && pwd )"
PROJECT_ROOT="$( cd "${SCRIPT_DIR}/.." && pwd )"
LAUNCH_AGENTS_DIR="${HOME}/Library/LaunchAgents"
UID_NUM="$(id -u)"

# ─── 实例 ───
# 同一台机器跑多套（如 dev + prod）时，每个 checkout 用 scripts/instance.env 声明自己是谁
# （不入库，字段见 instance.env.example）。没有该文件 = 默认实例，标签/端口/日志目录不变。
# 必须区分：否则在第二个 checkout 里 install 会覆盖第一套的 plist，把它的服务指到这边。
QUANT_INSTANCE=""
QUANT_PORT="8000"
QUANT_SKIP_SERVICES=""
if [[ -f "${SCRIPT_DIR}/instance.env" ]]; then source "${SCRIPT_DIR}/instance.env"; fi

LABEL_PREFIX="com.quant${QUANT_INSTANCE:+.${QUANT_INSTANCE}}"
LOG_DIR="${HOME}/Library/Logs/quant${QUANT_INSTANCE:+-${QUANT_INSTANCE}}"

SERVICES=()
for _name in scheduler uvicorn backup cn_intraday health snapshot ibwatch; do
    case " ${QUANT_SKIP_SERVICES} " in *" ${_name} "*) continue ;; esac
    SERVICES+=("${LABEL_PREFIX}.${_name}")
done

# ─── 工具 ───
log() { printf "\033[36m[quant]\033[0m %s\n" "$*"; }
err() { printf "\033[31m[quant ERR]\033[0m %s\n" "$*" >&2; }

ensure_dirs() {
    mkdir -p "${LAUNCH_AGENTS_DIR}" "${LOG_DIR}"
}

is_loaded() {
    launchctl print "gui/${UID_NUM}/$1" >/dev/null 2>&1
}

# 解析 web API token：环境变量 > 已安装 plist 旧值 > scripts/.quant_token > 自动生成
resolve_token() {
    if [[ -n "${QUANT_API_TOKEN:-}" ]]; then
        printf '%s' "${QUANT_API_TOKEN}"; return
    fi
    local installed="${LAUNCH_AGENTS_DIR}/${LABEL_PREFIX}.uvicorn.plist"
    if [[ -f "${installed}" ]]; then
        local t
        t="$(grep -A1 'QUANT_API_TOKEN' "${installed}" 2>/dev/null \
             | grep -oE '[0-9a-fA-F]{32,}' | head -1 || true)"
        if [[ -n "${t}" ]]; then printf '%s' "${t}"; return; fi
    fi
    local tokfile="${SCRIPT_DIR}/.quant_token"
    if [[ -f "${tokfile}" ]]; then cat "${tokfile}"; return; fi
    local gen; gen="$(openssl rand -hex 24)"
    printf '%s' "${gen}" > "${tokfile}"; chmod 600 "${tokfile}"
    printf '%s' "${gen}"
}

# 解析本机 python 解释器：QUANT_PYTHON > 当前 PATH 中的 python > python3
resolve_python() {
    if [[ -n "${QUANT_PYTHON:-}" ]]; then printf '%s' "${QUANT_PYTHON}"; return; fi
    command -v python 2>/dev/null || command -v python3 2>/dev/null
}

# 解析注册邀请码（短码）：环境变量 > 已安装 plist 旧值 > scripts/.quant_invite > 自动生成 8 位
resolve_invite() {
    if [[ -n "${QUANT_INVITE_CODE:-}" ]]; then
        printf '%s' "${QUANT_INVITE_CODE}"; return
    fi
    local installed="${LAUNCH_AGENTS_DIR}/${LABEL_PREFIX}.uvicorn.plist"
    if [[ -f "${installed}" ]]; then
        local v
        v="$(grep -A1 'QUANT_INVITE_CODE' "${installed}" 2>/dev/null \
             | grep -oE '<string>[^<]+</string>' | head -1 | sed -E 's|</?string>||g' || true)"
        if [[ -n "${v}" && "${v}" != "__QUANT_INVITE_CODE__" ]]; then printf '%s' "${v}"; return; fi
    fi
    local invfile="${SCRIPT_DIR}/.quant_invite"
    if [[ -f "${invfile}" ]]; then cat "${invfile}"; return; fi
    local gen; gen="$(openssl rand -hex 4)"   # 8 位十六进制，便于手输
    printf '%s' "${gen}" > "${invfile}"; chmod 600 "${invfile}"
    printf '%s' "${gen}"
}

# 把 instance.env 里的 SERVICE_ENV（全部服务）与 SERVICE_ENV_<服务名>（单个服务，优先）写进 plist
inject_env() {
    local file="$1" ref="SERVICE_ENV_$2[@]" kv
    for kv in ${SERVICE_ENV[@]+"${SERVICE_ENV[@]}"} ${!ref+"${!ref}"}; do
        plutil -replace "EnvironmentVariables.${kv%%=*}" -string "${kv#*=}" "${file}"
    done
}

# ─── 子命令 ───
cmd_install() {
    ensure_dirs
    local py py_dir token invite
    py="$(resolve_python)"
    if [[ -z "${py}" ]]; then err "找不到 python（先 conda activate quant 或设 QUANT_PYTHON）"; exit 1; fi
    py_dir="$(dirname "${py}")"
    token="$(resolve_token)"
    invite="$(resolve_invite)"
    log "实例        = ${QUANT_INSTANCE:-默认}（${LABEL_PREFIX}.*，端口 ${QUANT_PORT}）"
    log "python      = ${py}"
    log "project     = ${PROJECT_ROOT}"
    log "log dir     = ${LOG_DIR}"
    log "api token   = ${token:0:8}…（已注入，完整值见 ~/Library/LaunchAgents 与 scripts/.quant_token）"
    log "邀请码      = ${invite}  ← 注册新账号时填这个（也存于 scripts/.quant_invite）"

    for svc in "${SERVICES[@]}"; do
        name="${svc##*.}"
        src="${SCRIPT_DIR}/com.quant.${name}.plist"
        dst="${LAUNCH_AGENTS_DIR}/${svc}.plist"
        if [[ ! -f "${src}" ]]; then
            err "plist 模板缺失：${src}"; exit 1
        fi
        sed -e "s|<string>com\.quant\.${name}</string>|<string>${svc}</string>|" \
            -e "s|__PORT__|${QUANT_PORT}|g" \
            -e "s|__PYTHON__|${py}|g" \
            -e "s|__PYTHON_DIR__|${py_dir}|g" \
            -e "s|__PROJECT_ROOT__|${PROJECT_ROOT}|g" \
            -e "s|__LOG_DIR__|${LOG_DIR}|g" \
            -e "s|__QUANT_API_TOKEN__|${token}|g" \
            -e "s|__QUANT_INVITE_CODE__|${invite}|g" \
            -e "s|__BIND_HOST__|${QUANT_BIND_HOST:-127.0.0.1}|g" \
            "${src}" > "${dst}"
        inject_env "${dst}" "${name}"
        chmod 600 "${dst}"               # 含 API token
        log "rendered → ${dst}"
    done
    log "完成。下一步：./scripts/quant.sh start"
}

cmd_start() {
    ensure_dirs
    for svc in "${SERVICES[@]}"; do
        plist="${LAUNCH_AGENTS_DIR}/${svc}.plist"
        if [[ ! -f "${plist}" ]]; then
            err "plist 不存在：${plist}（先跑 install）"; exit 1
        fi
        if is_loaded "${svc}"; then
            log "${svc}: 已加载，kickstart"
            launchctl kickstart -k "gui/${UID_NUM}/${svc}" || true
        else
            launchctl bootstrap "gui/${UID_NUM}" "${plist}"
            log "${svc}: bootstrap"
        fi
    done
    sleep 1
    cmd_status
}

cmd_stop() {
    for svc in "${SERVICES[@]}"; do
        if is_loaded "${svc}"; then
            launchctl bootout "gui/${UID_NUM}/${svc}" || true
            log "${svc}: bootout"
        else
            log "${svc}: 未加载（跳过）"
        fi
    done
}

cmd_restart() {
    cmd_stop
    sleep 1
    cmd_start
}

cmd_status() {
    printf "%-27s %-10s %-10s %s\n" "service" "loaded" "pid" "last_exit"
    printf "%-27s %-10s %-10s %s\n" "-------" "------" "---" "---------"
    for svc in "${SERVICES[@]}"; do
        if is_loaded "${svc}"; then
            info="$(launchctl print "gui/${UID_NUM}/${svc}" 2>/dev/null)"
            pid="$(echo "${info}" | awk '/^[[:space:]]*pid =/ {print $3; exit}')"
            rc="$(echo "${info}" | awk '/^[[:space:]]*last exit code =/ {print $5; exit}')"
            printf "%-27s %-10s %-10s %s\n" "${svc}" "yes" "${pid:--}" "${rc:--}"
        else
            printf "%-27s %-10s %-10s %s\n" "${svc}" "no" "-" "-"
        fi
    done
    echo
    if [[ -n "${QUANT_SKIP_SERVICES}" ]]; then log "本实例停用: ${QUANT_SKIP_SERVICES}（见 scripts/instance.env）"; fi
    log "Logs: ${LOG_DIR}"
    # 按**实际绑定地址**打 URL：绑回环时宣传 LAN/mDNS 地址会让人误以为服务已暴露，
    # 或反过来对着连不上的地址白排查。绑定值从已装 plist 里读，而非猜。
    local bind
    bind="$(plutil -extract ProgramArguments.5 raw \
        "${LAUNCH_AGENTS_DIR}/${LABEL_PREFIX}.uvicorn.plist" 2>/dev/null || echo "")"
    if [[ "${bind}" == "127.0.0.1" || "${bind}" == "localhost" ]]; then
        log "URL: http://127.0.0.1:${QUANT_PORT}（仅本机；如需局域网访问：QUANT_BIND_HOST=0.0.0.0 ./scripts/quant.sh install）"
    else
        log "LAN URL: http://$(ipconfig getifaddr en0 2>/dev/null || echo localhost):${QUANT_PORT}"
        local_host="$(scutil --get LocalHostName 2>/dev/null || echo "")"
        [[ -n "${local_host}" ]] && log "mDNS URL: http://${local_host}.local:${QUANT_PORT}"
    fi
}

cmd_logs() {
    local target="${1:-all}"
    case "${target}" in
        scheduler)   tail -F "${LOG_DIR}/scheduler.log" ;;
        uvicorn)     tail -F "${LOG_DIR}/uvicorn.log" ;;
        backup)      tail -F "${LOG_DIR}/backup.log" ;;
        cn_intraday) tail -F "${LOG_DIR}/cn_intraday.log" ;;
        all|*)
            log "tailing scheduler + uvicorn + backup + cn_intraday (Ctrl-C 退出)"
            tail -F "${LOG_DIR}/scheduler.log" "${LOG_DIR}/uvicorn.log" "${LOG_DIR}/backup.log" "${LOG_DIR}/cn_intraday.log"
            ;;
    esac
}

cmd_build() {
    log "构建前端 web/dist…"
    cd "${PROJECT_ROOT}/web"
    npm run build
    log "完成。如果 uvicorn 在跑，新 dist 已被 StaticFiles 直接挑到（不需重启）。"
}

cmd_uninstall() {
    cmd_stop
    for svc in "${SERVICES[@]}"; do
        plist="${LAUNCH_AGENTS_DIR}/${svc}.plist"
        if [[ -f "${plist}" ]]; then
            rm "${plist}"
            log "removed ${plist}"
        fi
    done
}

# ─── dispatch ───
case "${1:-}" in
    install|start|stop|restart|status|logs|build|uninstall)
        "cmd_${1}" "${@:2}"
        ;;
    *)
        cat <<EOF
usage: $0 <command>

  install      复制 plist 到 ~/Library/LaunchAgents（首次部署）
  start        加载 + 启动两个服务
  stop         停止 + 卸载
  restart      重启
  status       查看运行状态
  logs [name]  tail 日志（name=scheduler|uvicorn|backup|cn_intraday|all）
  build        构建前端 web/dist
  uninstall    彻底卸载

访问地址（启动后）：
  http://127.0.0.1:${QUANT_PORT}        默认仅本机监听
  局域网访问需显式开启：QUANT_BIND_HOST=0.0.0.0 ./scripts/quant.sh install
EOF
        exit 1
        ;;
esac
