#!/bin/bash
#
# 微舱（MicroCapsule）卸载脚本
# 用法: sudo bash uninstall.sh
#
set -euo pipefail

INSTALL_DIR="/opt/microcapsule"
SERVICE_NAME="microcapsule"

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m'

if [ "$(id -u)" -ne 0 ]; then
    echo -e "${RED}[ERROR]${NC} 请使用 sudo 运行此卸载脚本"
    exit 1
fi

echo -e "${YELLOW}即将卸载微舱（MicroCapsule）平台...${NC}"
echo -e "  安装目录: ${INSTALL_DIR}"
echo -e "  服务名:   ${SERVICE_NAME}"

# 1. 停止并禁用服务
if systemctl list-unit-files 2>/dev/null | grep -q "^${SERVICE_NAME}.service"; then
    echo -e "${GREEN}[INFO]${NC} 停止并禁用服务 ${SERVICE_NAME}..."
    systemctl stop ${SERVICE_NAME} 2>/dev/null || true
    systemctl disable ${SERVICE_NAME} 2>/dev/null || true
    rm -f /etc/systemd/system/${SERVICE_NAME}.service
    systemctl daemon-reload
fi

# 2. 删除安装目录（含数据！）
if [ -d "${INSTALL_DIR}" ]; then
    echo ""
    echo -e "${RED}⚠️  以下操作将永久删除 ${INSTALL_DIR}（包括 data/ 全部业务数据），且无法恢复！${NC}"
    read -p "确认删除? 输入 yes 继续: " confirm
    if [ "${confirm}" != "yes" ]; then
        echo -e "${YELLOW}已取消卸载，未做任何删除。${NC}"
        exit 0
    fi
    rm -rf "${INSTALL_DIR}"
    echo -e "${GREEN}[INFO]${NC} 已删除 ${INSTALL_DIR}"
fi

echo -e "${GREEN}========================================================${NC}"
echo -e "${GREEN}  ✅ 微舱平台已卸载${NC}"
echo -e "${GREEN}========================================================${NC}"
