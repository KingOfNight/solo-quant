#!/usr/bin/env bash
# 本机 SQLite 库定时备份：quant.db（行情）+ app.db（用户/回测/实盘净值等应用状态）。
# 流程：sqlite3 .backup 在线一致性快照（写入中也安全）→ 完整性校验 → gzip → 轮转保留最近 N 份。
# 由 launchd(com.quant.backup) 每日触发；也可手动运行：./scripts/backup_db.sh
#
# 可用环境变量覆盖默认：
#   QUANT_DB          行情库路径（默认 <项目>/crawler/db/quant.db）
#   QUANT_APP_DB      应用库路径（默认 <项目>/server/app.db）
#   QUANT_BACKUP_DIR  备份目录（默认 ~/quant_backups；指向外接盘/云同步目录可获异地容灾）
#   QUANT_BACKUP_KEEP 保留份数（默认 14）
#
# ⚠️ 安全：app.db 含真实账户净值/持仓等金融隐私。默认备份到本机 ~/quant_backups（FileVault 加密）。
#    若把 QUANT_BACKUP_DIR 指向云同步目录做异地备份，务必确保该目录端到端加密。
set -eu

SCRIPT_DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" && pwd )"
PROJECT_ROOT="$( cd "${SCRIPT_DIR}/.." && pwd )"

DB="${QUANT_DB:-${PROJECT_ROOT}/crawler/db/quant.db}"
APP_DB="${QUANT_APP_DB:-${PROJECT_ROOT}/server/app.db}"
BACKUP_DIR="${QUANT_BACKUP_DIR:-${HOME}/quant_backups}"
KEEP="${QUANT_BACKUP_KEEP:-14}"

ts()  { date '+%Y-%m-%d %H:%M:%S'; }
log() { printf '%s [backup] %s\n' "$(ts)" "$*"; }

mkdir -p "${BACKUP_DIR}"

# backup_one <src_db> <name> <required|optional>
backup_one() {
    local src="$1" name="$2" mode="$3"
    if [[ ! -f "${src}" ]]; then
        if [[ "${mode}" == "required" ]]; then
            log "ERROR: 源 DB 不存在：${src}"; return 1
        fi
        log "跳过（不存在）：${src}"; return 0
    fi

    local stamp tmp final ic cnt
    stamp="$(date '+%Y%m%d-%H%M%S')"
    tmp="${BACKUP_DIR}/.${name}.${stamp}.tmp"
    final="${BACKUP_DIR}/${name}.${stamp}.db.gz"
    log "源 DB: ${src} ($(du -h "${src}" | cut -f1))"

    # 1) 在线一致性快照（SQLite backup API，并发写入下仍得完整快照）
    if ! sqlite3 "${src}" ".backup '${tmp}'"; then
        log "ERROR: sqlite3 .backup 失败：${src}"; rm -f "${tmp}"; return 1
    fi
    # 2) 完整性校验：损坏则丢弃，绝不顶替好备份
    ic="$(sqlite3 "${tmp}" 'PRAGMA integrity_check;' | head -1)"
    if [[ "${ic}" != "ok" ]]; then
        log "ERROR: 完整性校验失败（${ic}），丢弃：${src}"; rm -f "${tmp}"; return 1
    fi
    # 3) 压缩
    gzip -c "${tmp}" > "${final}"; rm -f "${tmp}"
    log "已生成: ${final} ($(du -h "${final}" | cut -f1))"
    # 4) 轮转（按修改时间保留最近 KEEP 份，bash 3.2 兼容）
    ls -1t "${BACKUP_DIR}/${name}".*.db.gz 2>/dev/null | tail -n +$((KEEP + 1)) | while IFS= read -r f; do
        rm -f "${f}" && log "轮转删除: $(basename "${f}")"
    done
    cnt="$(ls -1 "${BACKUP_DIR}/${name}".*.db.gz 2>/dev/null | wc -l | tr -d ' ')"
    log "${name} 完成，保留 ${cnt} 份"
}

backup_one "${DB}" "quant.db" "required"
backup_one "${APP_DB}" "app.db" "optional" || log "app.db 备份未完成（不影响行情库备份）"

log "全部完成，目录 ${BACKUP_DIR}"
