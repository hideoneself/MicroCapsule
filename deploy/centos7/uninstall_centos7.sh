#!/usr/bin/env bash
#
# 微舱（MicroCapsule）CentOS 7 卸载脚本
# ============================================================
# 默认仅停止并移除服务，保留安装目录与数据。
# 加 --purge 彻底删除安装目录（含数据库、日志、微应用）。
#
#   sudo bash deploy/centos7/uninstall_centos7.sh            # 保留数据
#   sudo bash deploy/centos7/uninstall_centos7.sh --purge    # 彻底删除
#
set -uo pipefail

INSTALL_DIR="${INSTALL_DIR:-/opt/microcapsule}"
# 预编译 Python 的固定前缀（与 install_centos7.sh 一致）
PY_ROOT="${PY_ROOT:-/opt/microcapsule-build}"
SERVICE_NAME="${SERVICE_NAME:-microcapsule}"
SERVICE_USER="${SERVICE_USER:-microcapsule}"
PORT="${PORT:-8080}"
PURGE=0
[[ "${1:-}" == "--purge" ]] && PURGE=1

if [[ $EUID -ne 0 ]]; then echo "请用 root 运行"; exit 1; fi

echo "停止并禁用服务 $SERVICE_NAME ..."
systemctl stop "$SERVICE_NAME" 2>/dev/null || true
systemctl disable "$SERVICE_NAME" 2>/dev/null || true
rm -f "/etc/systemd/system/${SERVICE_NAME}.service"
systemctl daemon-reload

echo "关闭防火墙端口 ${PORT}/tcp ..."
if systemctl is-active firewalld >/dev/null 2>&1; then
    firewall-cmd --permanent --remove-port="${PORT}/tcp" >/dev/null 2>&1 || true
    firewall-cmd --reload >/dev/null 2>&1 || true
fi

if [[ "$PURGE" == "1" ]]; then
    echo "彻底删除安装目录 $INSTALL_DIR ..."
    rm -rf "$INSTALL_DIR"
    echo "删除预编译 Python 运行时 $PY_ROOT ..."
    rm -rf "$PY_ROOT"
    echo "删除服务用户 $SERVICE_USER ..."
    userdel "$SERVICE_USER" 2>/dev/null || true
    rm -f /etc/ld.so.conf.d/microcapsule-python.conf 2>/dev/null && ldconfig
    echo "已彻底卸载。"
else
    echo "已移除服务，数据保留在 $INSTALL_DIR"
    echo "（预编译 Python 运行时 $PY_ROOT 亦保留）"
fi
