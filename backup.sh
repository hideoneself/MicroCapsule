#!/bin/bash
#
# 微舱（MicroCapsule）数据备份脚本
#
# 用法:
#   sudo bash backup.sh                    # 备份到 /opt/microcapsule_backups/
#   BACKUP_DIR=/data/backups sudo bash backup.sh   # 自定义备份目录
#   BACKUP_INCLUDE_UPGRADES=1 sudo bash backup.sh  # 连同 data/upgrades 一起备份
#
# 备份内容:
#   - data/platform.db   （SQLite 在线一致性备份，非简单文件拷贝）
#   - config.ini         （含 secret_key，恢复后保持一致）
#   - apps/              （已部署的微应用）
#   - uploads/           （上传记录）
#   - data/ 其余目录      （默认排除 upgrades，它可由升级包重新生成且体积大）
#
# 恢复步骤（示例）:
#   sudo systemctl stop microcapsule
#   sudo tar -xzf /opt/microcapsule_backups/microcapsule_backup_XXXX.tar.gz -C /opt/microcapsule
#   sudo chown -R micro:micro /opt/microcapsule
#   sudo systemctl start microcapsule
#
set -euo pipefail

INSTALL_DIR="${INSTALL_DIR:-/opt/microcapsule}"
BACKUP_DIR="${BACKUP_DIR:-/opt/microcapsule_backups}"
TS=$(date +%Y%m%d_%H%M%S)
STAGE=$(mktemp -d)
OUT_FILE="${BACKUP_DIR}/microcapsule_backup_${TS}.tar.gz"

if [ "$(id -u)" -ne 0 ] && [ "${ALLOW_NON_ROOT:-0}" != "1" ]; then
    echo "[ERROR] 请使用 sudo 运行此备份脚本"
    exit 1
fi

if [ ! -d "${INSTALL_DIR}" ]; then
    echo "[ERROR] 未找到安装目录 ${INSTALL_DIR}，请确认已安装平台"
    exit 1
fi

echo "[INFO] 开始备份微舱数据..."

# 1) SQLite 在线一致性备份（处理 WAL 未合并的页）
DB_FILE="${INSTALL_DIR}/data/platform.db"
if [ -f "${DB_FILE}" ]; then
    mkdir -p "${STAGE}/data"
    python3 - "${DB_FILE}" "${STAGE}/data/platform.db" <<'PY'
import sqlite3
import sys

src, dst = sys.argv[1], sys.argv[2]
conn = sqlite3.connect(src)
try:
    out = sqlite3.connect(dst)
    try:
        conn.backup(out)
    finally:
        out.close()
finally:
    conn.close()
PY
    echo "[INFO] 数据库备份完成"
else
    echo "[WARN] 未找到 ${DB_FILE}，跳过数据库备份"
fi

# 2) config.ini（含 secret_key，恢复后登录态/加密保持一致）
if [ -f "${INSTALL_DIR}/config.ini" ]; then
    cp -a "${INSTALL_DIR}/config.ini" "${STAGE}/"
fi

# 3) apps/ 与 uploads/
for d in apps uploads; do
    if [ -d "${INSTALL_DIR}/${d}" ]; then
        cp -a "${INSTALL_DIR}/${d}" "${STAGE}/${d}"
    fi
done

# 4) data/ 其余内容（默认排除 upgrades）
if [ -d "${INSTALL_DIR}/data" ]; then
    mkdir -p "${STAGE}/data"
    if [ "${BACKUP_INCLUDE_UPGRADES:-0}" = "1" ]; then
        tar -C "${INSTALL_DIR}/data" -cf - . | tar -C "${STAGE}/data" -xf -
    else
        tar -C "${INSTALL_DIR}/data" --exclude=upgrades -cf - . | tar -C "${STAGE}/data" -xf -
    fi
fi

# 5) 打包
mkdir -p "${BACKUP_DIR}"
tar -C "${STAGE}" -czf "${OUT_FILE}" .
SIZE_KB=$(du -k "${OUT_FILE}" | cut -f1)
rm -rf "${STAGE}"

echo "[INFO] 备份完成: ${OUT_FILE} (${SIZE_KB} KB)"
echo "[INFO] 建议将备份文件复制到其他机器或存储，防止服务器故障丢失"
