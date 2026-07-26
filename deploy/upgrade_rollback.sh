#!/usr/bin/env bash
#
# 微舱（MicroCapsule）平台回滚脚本
# --------------------------------------------------
# 使用某个历史备份回滚平台代码：
#
#     sudo BACKEND_DIR=/opt/microcapsule/backend \
#          BACKUP=/opt/microcapsule/backend/data/upgrades/backups/backend_1.1.0_xxx.tar.gz \
#          bash deploy/upgrade_rollback.sh
#
# 注意：回滚仅还原代码与配置，不会回退数据库结构。若升级包含破坏性的
#       数据库迁移，回滚前请自行评估数据兼容性。
#
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BACKEND_DIR="${BACKEND_DIR:-$(cd "$SCRIPT_DIR/.." && pwd)}"
UPGRADE_DIR="${UPGRADE_DIR:-$BACKEND_DIR/data/upgrades}"
SERVICE_NAME="${SERVICE_NAME:-microcapsule}"
BACKUP="${BACKUP:-}"
RESTART_DELAY="${RESTART_DELAY:-3}"

LOG_FILE="$UPGRADE_DIR/upgrade_apply.log"
mkdir -p "$UPGRADE_DIR"
log() { echo "[$(date '+%Y-%m-%d %H:%M:%S')] [rollback] $*" | tee -a "$LOG_FILE"; }

log "==================== 开始回滚 ===================="
sleep "$RESTART_DELAY"

if [[ -z "$BACKUP" || ! -f "$BACKUP" ]]; then
    log "错误：备份文件不存在: ${BACKUP:-<空>}"
    exit 1
fi
if ! tar tzf "$BACKUP" >/dev/null 2>&1; then
    log "错误：备份文件不是合法的 tar.gz"
    exit 1
fi
log "使用备份: $BACKUP"

# 停止服务
HAS_SYSTEMD=0
if command -v systemctl >/dev/null 2>&1 && \
   systemctl list-unit-files 2>/dev/null | grep -q "^${SERVICE_NAME}\.service"; then
    HAS_SYSTEMD=1
fi
if [[ "$HAS_SYSTEMD" == "1" ]]; then
    log "停止服务 $SERVICE_NAME ..."
    systemctl stop "$SERVICE_NAME" 2>>"$LOG_FILE" || log "警告：停止服务失败"
fi

# 还原代码（保留数据/日志/上传/用户微应用；config.ini 从备份还原）
FIRST_ENTRY="$(tar tzf "$BACKUP" | head -1)"
PREFIX="${FIRST_ENTRY%%/*}/"
log "还原代码（strip=1，前缀=$PREFIX）..."
tar xzf "$BACKUP" -C "$BACKEND_DIR" --strip-components=1 \
    --exclude="${PREFIX}data" --exclude="${PREFIX}data/*" \
    --exclude="${PREFIX}logs" --exclude="${PREFIX}logs/*" \
    --exclude="${PREFIX}uploads" --exclude="${PREFIX}uploads/*" \
    --exclude="${PREFIX}apps" --exclude="${PREFIX}apps/*" \
    2>>"$LOG_FILE" \
    && log "代码还原完成" || { log "错误：还原失败"; exit 1; }

# 依赖回滚（离线）
if [[ -x "$BACKEND_DIR/venv/bin/pip" && -f "$BACKEND_DIR/requirements.txt" && -d "$BACKEND_DIR/wheels" ]]; then
    log "离线还原依赖 ..."
    "$BACKEND_DIR/venv/bin/pip" install --no-index --find-links "$BACKEND_DIR/wheels" \
        -r "$BACKEND_DIR/requirements.txt" >>"$LOG_FILE" 2>&1 \
        && log "依赖还原完成" || log "警告：依赖还原出现问题"
fi

NEW_VER="unknown"
[[ -f "$BACKEND_DIR/VERSION" ]] && NEW_VER="$(tr -d '[:space:]' < "$BACKEND_DIR/VERSION")"

if [[ "$HAS_SYSTEMD" == "1" ]]; then
    log "重启服务 $SERVICE_NAME ..."
    systemctl start "$SERVICE_NAME" 2>>"$LOG_FILE" && log "服务已启动" \
        || { log "错误：服务启动失败"; exit 1; }
else
    log "请手动重启平台进程以完成回滚。"
fi

log "==================== 回滚完成，当前版本: $NEW_VER ===================="
exit 0
