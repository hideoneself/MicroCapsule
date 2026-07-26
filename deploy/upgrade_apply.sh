#!/usr/bin/env bash
#
# 微舱（MicroCapsule）平台一键升级脚本
# --------------------------------------------------
# 由"平台升级"页面自动触发，或由运维手动执行：
#
#     sudo BACKEND_DIR=/opt/microcapsule/backend bash deploy/upgrade_apply.sh
#
# 流程：备份当前版本 -> 停服务 -> 覆盖代码(保留 config/数据/微应用) ->
#       离线安装依赖 -> 迁移数据库 -> 重启服务。
# 全程日志写入 $UPGRADE_DIR/upgrade_apply.log。
#
set -uo pipefail

# ---- 参数（均可用环境变量覆盖）----
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BACKEND_DIR="${BACKEND_DIR:-$(cd "$SCRIPT_DIR/.." && pwd)}"
UPGRADE_DIR="${UPGRADE_DIR:-$BACKEND_DIR/data/upgrades}"
SERVICE_NAME="${SERVICE_NAME:-microcapsule}"
PACKAGE="${PACKAGE:-$UPGRADE_DIR/pending/package.tar.gz}"
RESTART_DELAY="${RESTART_DELAY:-3}"

BACKUP_DIR="$UPGRADE_DIR/backups"
LOG_FILE="$UPGRADE_DIR/upgrade_apply.log"
TS="$(date +%Y%m%d-%H%M%S)"

mkdir -p "$UPGRADE_DIR" "$BACKUP_DIR"

log() { echo "[$(date '+%Y-%m-%d %H:%M:%S')] $*" | tee -a "$LOG_FILE"; }

log "==================== 开始升级 ===================="
log "BACKEND_DIR=$BACKEND_DIR"
log "PACKAGE=$PACKAGE"
log "SERVICE_NAME=$SERVICE_NAME"

# 给 HTTP 响应留出返回时间（由页面触发时）
sleep "$RESTART_DELAY"

# ---- 前置校验 ----
if [[ ! -f "$PACKAGE" ]]; then
    log "错误：升级包不存在: $PACKAGE"
    exit 1
fi
if ! tar tzf "$PACKAGE" >/dev/null 2>&1; then
    log "错误：升级包不是合法的 tar.gz"
    exit 1
fi

CUR_VER="unknown"
[[ -f "$BACKEND_DIR/VERSION" ]] && CUR_VER="$(tr -d '[:space:]' < "$BACKEND_DIR/VERSION")"
log "当前版本: $CUR_VER"

# 目标版本（从包内 VERSION 读取，仅用于日志）
TARGET_VER="$(tar xzf "$PACKAGE" -O --wildcards '*VERSION' 2>/dev/null | head -1 | tr -d '[:space:]' || true)"
log "目标版本: ${TARGET_VER:-未知}"

# ---- 1. 备份当前版本（排除运行时/体积大目录）----
BACKEND_PARENT="$(dirname "$BACKEND_DIR")"
BACKEND_BASE="$(basename "$BACKEND_DIR")"
BACKUP_FILE="$BACKUP_DIR/backend_${CUR_VER}_${TS}.tar.gz"
log "备份当前版本 -> $BACKUP_FILE"
tar czf "$BACKUP_FILE" -C "$BACKEND_PARENT" \
    --exclude="$BACKEND_BASE/venv" \
    --exclude="$BACKEND_BASE/data" \
    --exclude="$BACKEND_BASE/logs" \
    --exclude="$BACKEND_BASE/uploads" \
    --exclude="$BACKEND_BASE/apps" \
    --exclude='*/__pycache__' \
    --exclude='*.pyc' \
    "$BACKEND_BASE" 2>>"$LOG_FILE" \
    && log "备份完成" || { log "错误：备份失败，中止升级"; exit 1; }

# ---- 2. 停止服务 ----
HAS_SYSTEMD=0
if command -v systemctl >/dev/null 2>&1 && \
   systemctl list-unit-files 2>/dev/null | grep -q "^${SERVICE_NAME}\.service"; then
    HAS_SYSTEMD=1
fi
if [[ "$HAS_SYSTEMD" == "1" ]]; then
    log "停止服务 $SERVICE_NAME ..."
    systemctl stop "$SERVICE_NAME" 2>>"$LOG_FILE" || log "警告：停止服务失败（可能未运行）"
else
    log "未检测到 systemd 服务，跳过停止（请确保平台进程已停止后再继续覆盖）"
fi

# ---- 3. 覆盖代码（保留 config.ini / 数据 / 用户微应用）----
FIRST_ENTRY="$(tar tzf "$PACKAGE" | head -1)"
if [[ "$FIRST_ENTRY" == backend/* ]]; then
    STRIP=1; PREFIX="backend/"
else
    STRIP=0; PREFIX=""
fi
log "解压覆盖代码（strip=$STRIP，保留配置与用户数据）..."
tar xzf "$PACKAGE" -C "$BACKEND_DIR" --strip-components="$STRIP" \
    --exclude="${PREFIX}config.ini" \
    --exclude="${PREFIX}data" --exclude="${PREFIX}data/*" \
    --exclude="${PREFIX}logs" --exclude="${PREFIX}logs/*" \
    --exclude="${PREFIX}uploads" --exclude="${PREFIX}uploads/*" \
    --exclude="${PREFIX}apps" --exclude="${PREFIX}apps/*" \
    2>>"$LOG_FILE" \
    && log "代码覆盖完成" || { log "错误：解压失败"; exit 1; }

# ---- 4. 离线安装依赖 ----
VENV_PY="$BACKEND_DIR/venv/bin/python"
VENV_PIP="$BACKEND_DIR/venv/bin/pip"
if [[ -x "$VENV_PIP" && -f "$BACKEND_DIR/requirements.txt" ]]; then
    if [[ -d "$BACKEND_DIR/wheels" ]]; then
        log "离线安装依赖（--no-index --find-links wheels）..."
        "$VENV_PIP" install --no-index --find-links "$BACKEND_DIR/wheels" \
            -r "$BACKEND_DIR/requirements.txt" >>"$LOG_FILE" 2>&1 \
            && log "依赖安装完成" || log "警告：依赖安装出现问题，请检查日志"
    else
        log "未发现 wheels/ 目录，跳过依赖安装"
    fi
else
    log "未发现 venv 或 requirements.txt，跳过依赖安装"
fi

# ---- 5. 数据库迁移 ----
# SQLite 由应用启动时自动补列；MySQL/Oracle 若配置了 alembic 则执行迁移
if [[ -f "$BACKEND_DIR/alembic.ini" && -x "$BACKEND_DIR/venv/bin/alembic" ]]; then
    log "执行数据库迁移 alembic upgrade head ..."
    ( cd "$BACKEND_DIR" && "$BACKEND_DIR/venv/bin/alembic" upgrade head ) >>"$LOG_FILE" 2>&1 \
        && log "数据库迁移完成" || log "提示：alembic 迁移跳过/失败（SQLite 可忽略，应用启动会自动补列）"
fi

# ---- 6. 归档升级包并重启 ----
mkdir -p "$UPGRADE_DIR/applied"
mv -f "$PACKAGE" "$UPGRADE_DIR/applied/package_${TS}.tar.gz" 2>>"$LOG_FILE" || true
rm -f "$UPGRADE_DIR/pending/manifest.json" 2>>"$LOG_FILE" || true

NEW_VER="unknown"
[[ -f "$BACKEND_DIR/VERSION" ]] && NEW_VER="$(tr -d '[:space:]' < "$BACKEND_DIR/VERSION")"
cat > "$UPGRADE_DIR/last_upgrade.json" <<EOF
{"from":"$CUR_VER","to":"$NEW_VER","time":"$(date '+%Y-%m-%d %H:%M:%S')","backup":"$BACKUP_FILE","result":"ok"}
EOF

if [[ "$HAS_SYSTEMD" == "1" ]]; then
    log "重启服务 $SERVICE_NAME ..."
    systemctl start "$SERVICE_NAME" 2>>"$LOG_FILE" && log "服务已启动" \
        || { log "错误：服务启动失败，请检查 journalctl -u $SERVICE_NAME"; exit 1; }
else
    log "请手动重启平台进程以完成升级。"
fi

log "==================== 升级完成: $CUR_VER -> $NEW_VER ===================="
exit 0
