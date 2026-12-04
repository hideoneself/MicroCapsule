#!/bin/bash
#
# 微舱 — 容器沙箱运行时离线包准备脚本
#
# 在有网络的 Ubuntu 22.04 机器上运行，下载 bubblewrap（rootless 容器沙箱）
# 及其依赖的 .deb，输出到项目根目录 runtime-debs/，
# 与 install.sh、platform_dist.tar.gz 一起拷贝到内网服务器，
# 安装时配合 ENABLE_CONTAINER_SANDBOX=1 使用。
#
# 用法:
#   chmod +x tools/prepare_offline_runtime.sh
#   ./tools/prepare_offline_runtime.sh
#
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
OUT_DIR="${1:-$(cd "${SCRIPT_DIR}/.." && pwd)/runtime-debs}"

mkdir -p "${OUT_DIR}"
cd "${OUT_DIR}"

echo "[INFO] 下载 bubblewrap 离线安装包到 ${OUT_DIR} ..."
apt-get download bubblewrap

echo ""
echo "========================================================"
echo "  ✅ 完成！将整个 runtime-debs/ 目录与 install.sh、"
echo "     platform_dist.tar.gz 放在同一目录上传到内网服务器"
echo ""
echo "  内网安装时执行:"
echo "    ENABLE_CONTAINER_SANDBOX=1 sudo bash install.sh"
echo "  （install.sh 会优先从 runtime-debs/ 离线安装 bubblewrap）"
echo "========================================================"
