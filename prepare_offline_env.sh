#!/bin/bash
#
# 微舱（MicroCapsule）— 离线环境依赖准备脚本
#
# 用途：在有网络的 Ubuntu 22.04 机器上运行，下载所有 Linux 兼容的
#       .whl 离线依赖包到 backend/wheels/ 目录，供后续离线部署使用。
#
# 用法:
#   chmod +x prepare_offline_env.sh
#   ./prepare_offline_env.sh
#
# 输出:
#   backend/wheels/  — 包含所有平台核心依赖 + pip 自身的 .whl 文件
#
set -euo pipefail

RED='"'"'[0;31m'"'"'
GREEN='"'"'[0;32m'"'"'
YELLOW='"'"'[1;33m'"'"'
CYAN='"'"'[0;36m'"'"'
NC='"'"'[0m'"'"'

log_info()  { echo -e "${GREEN}[INFO]${NC} $1"; }
log_warn()  { echo -e "${YELLOW}[WARN]${NC} $1"; }
log_error() { echo -e "${RED}[ERROR]${NC} $1"; }
log_step()  { echo -e "${CYAN}[STEP]${NC} $1"; }

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
WHEELS_DIR="${SCRIPT_DIR}/backend/wheels"
REQ_FILE="${SCRIPT_DIR}/backend/requirements.txt"

# ---- 检查 Python 环境 ----
log_step "检查运行环境..."

if [ ! -f "$REQ_FILE" ]; then
    log_error "未找到 requirements.txt: ${REQ_FILE}"
    log_info "请将此脚本放置于项目根目录（与 backend/ 同级）后运行"
    exit 1
fi

PYTHON_BIN=$(command -v python3 || command -v python || echo "")
if [ -z "$PYTHON_BIN" ]; then
    log_error "未找到 Python 3，请先安装: sudo apt install -y python3 python3-pip"
    exit 1
fi

PY_VERSION=$($PYTHON_BIN -c '"'"'import sys; print("%d.%d" % sys.version_info[:2])'"'"')
log_info "Python 版本: ${PY_VERSION}（需要 3.10+）"

# 检查 pip（使用 ensurepip 自举）
if ! $PYTHON_BIN -m pip --version >/dev/null 2>&1; then
    log_warn "未检测到 pip，尝试 ensurepip 自举安装..."
    $PYTHON_BIN -m ensurepip --upgrade --quiet 2>/dev/null || {
        log_error "pip 安装失败，请手动执行: sudo apt install -y python3-pip"
        exit 1
    }
    log_info "pip 已通过 ensurepip 安装"
fi

log_info "pip 版本: $($PYTHON_BIN -m pip --version 2>/dev/null | head -1)"

# ---- 创建 wheels 目录 ----
log_step "创建 wheels 目录..."
mkdir -p "$WHEELS_DIR"

# ---- 下载依赖 ----
log_step "下载 Linux 平台离线依赖到 ${WHEELS_DIR} ..."

# 第 1 轮：尝试下载预编译 manylinux wheel
log_info "第 1 轮：尝试下载预编译 manylinux wheel..."
cd "$SCRIPT_DIR/backend"

$PYTHON_BIN -m pip download \
    -r "$REQ_FILE" \
    -d "$WHEELS_DIR" \
    --only-binary=:all: \
    --platform manylinux2014_x86_64 \
    --platform manylinux_2_28_x86_64 \
    --python-version 310 \
    --implementation cp \
    -q 2>/dev/null || log_warn "部分包没有预编译 manylinux wheel，进入第 2 轮..."

# 第 2 轮：下载剩余依赖（允许源码编译）
log_info "第 2 轮：下载剩余依赖（允许源码编译）..."
$PYTHON_BIN -m pip download \
    -r "$REQ_FILE" \
    -d "$WHEELS_DIR" \
    -q || true

# 第 3 轮：下载 pip 自身 wheel（供完全离线环境安装 pip 使用）
log_step "下载 pip 自身 wheel..."
$PYTHON_BIN -m pip download pip -d "$WHEELS_DIR" -q 2>/dev/null || true

# 统计结果
WHL_COUNT=$(ls -1 "$WHEELS_DIR"/*.whl 2>/dev/null | wc -l)
SRC_COUNT=$(ls -1 "$WHEELS_DIR"/*.tar.gz 2>/dev/null | wc -l)
log_info "离线依赖下载完成：${WHL_COUNT} 个 wheel + ${SRC_COUNT} 个源码包"

if [ "$WHL_COUNT" -eq 0 ] && [ "$SRC_COUNT" -eq 0 ]; then
    log_error "下载失败，请检查网络连接"
    exit 1
fi

# ---- 清理临时文件 ----
# 注意：第 3 轮下载的 pip-*.whl 必须保留，供离线环境的 pip 自举安装使用（install.sh 依赖），
# 此处不再删除它们。
log_step "清理临时文件..."

# ---- 生成校验信息 ----
log_step "生成依赖校验信息..."
cd "$WHEELS_DIR"
md5sum *.whl *.tar.gz 2>/dev/null > checksums.md5 || true
log_info "校验文件已生成: ${WHEELS_DIR}/checksums.md5"

# ---- 完成 ----
echo ""
echo -e "${GREEN}========================================================${NC}"
echo -e "${GREEN}  ✅ 离线环境准备完成！${NC}"
echo -e "${GREEN}========================================================${NC}"
echo ""
echo -e "  wheels 目录: ${CYAN}${WHEELS_DIR}${NC}"
echo -e "  共 ${WHL_COUNT} 个 wheel 文件，${SRC_COUNT} 个源码包"
echo ""
echo -e "  下一步："
echo -e "  1. 将 wheels/ 目录复制回开发机项目中的 ${CYAN}backend/wheels/${NC}"
echo -e "     (如果本机就是开发机，直接执行 build_dist.py 即可)"
echo -e "  2. 在开发机上执行: ${CYAN}cd backend && python build_dist.py${NC}"
echo -e "  3. 将生成的 platform_dist.tar.gz + install.sh 上传到内网服务器"
echo -e "  4. 在内网服务器执行: ${CYAN}sudo bash install.sh${NC}"
echo -e "     (install.sh 会自动检测 wheels/ 目录并使用离线安装)"
echo ""
echo -e "${GREEN}========================================================${NC}"
