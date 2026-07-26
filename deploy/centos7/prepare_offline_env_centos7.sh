#!/usr/bin/env bash
#
# 制作 CentOS 7 用的 Python 3.10 预编译包
# ==================================================================
# ⚠ 如果你已经有 python310_prebuilt.tar.gz（把它放到 backend/ 下即可），
#   **不需要运行本脚本**。直接跑 install_centos7.sh 就行。
#
# 本脚本仅在需要自己重新制作预编译包时使用。它在一台【联网的 CentOS 7】
# 构建机上，从源码编译出与目标机二进制兼容（glibc 2.17）的 Python 3.10，
# 并连同自建 OpenSSL 1.1.1 一起打成 python310_prebuilt.tar.gz。
#
# 为什么要自带 OpenSSL：
#   CentOS 7 自带 OpenSSL 1.0.2，而 Python 3.10 的 ssl 模块要求 1.1.1+。
#   不自带的话 ssl / pip / HTTPS 全部不可用。
#
# 关于固定前缀：
#   编译前缀固定为 /opt/microcapsule-build（会被写死进 pip 的 shebang 和
#   _ssl.so 的 RUNPATH），目标机必须解压到同一路径，install_centos7.sh
#   已按此实现。请勿修改 PY_PREFIX，除非你同步改了安装脚本。
#
# 用法：
#   sudo bash deploy/centos7/prepare_offline_env_centos7.sh
#
# 产物：
#   backend/python310_prebuilt.tar.gz   （顶层为 python/ 与 ssl/）
#
set -euo pipefail

PY_VERSION="${PY_VERSION:-3.10.16}"
OPENSSL_VERSION="${OPENSSL_VERSION:-1.1.1w}"
PY_PREFIX="${PY_PREFIX:-/opt/microcapsule-build}"
JOBS="${JOBS:-$(nproc)}"
BUILD_DIR="${BUILD_DIR:-/tmp/mc_pybuild}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BACKEND_DIR="$(cd "$SCRIPT_DIR/../.." && pwd)"
OUT_TARBALL="$BACKEND_DIR/python310_prebuilt.tar.gz"

echo "=================================================================="
echo " 制作 CentOS 7 用 Python 预编译包"
echo " Python  : $PY_VERSION"
echo " OpenSSL : $OPENSSL_VERSION"
echo " 前缀    : $PY_PREFIX  （固定，勿改）"
echo "=================================================================="

[[ $EUID -eq 0 ]] || { echo "请用 root 运行（需要 yum 装编译依赖）"; exit 1; }

if [[ -f "$OUT_TARBALL" ]]; then
    echo "已存在 $OUT_TARBALL"
    read -r -p "覆盖重新编译？[y/N] " a; [[ "$a" == "y" || "$a" == "Y" ]] || exit 0
fi

# ---- 1. 编译依赖 ----
echo "[1/5] 安装编译依赖 ..."
yum -y groupinstall "Development Tools"
yum -y install gcc gcc-c++ make wget tar xz perl \
    zlib-devel bzip2-devel ncurses-devel sqlite-devel readline-devel \
    tk-devel gdbm-devel libffi-devel xz-devel libuuid-devel expat-devel

mkdir -p "$BUILD_DIR" "$PY_PREFIX"
cd "$BUILD_DIR"

# ---- 2. 编译 OpenSSL 1.1.1（Python 3.10 的 ssl 模块需要）----
echo "[2/5] 编译 OpenSSL $OPENSSL_VERSION ..."
SSL_PREFIX="$PY_PREFIX/ssl"
if [[ ! -x "$SSL_PREFIX/bin/openssl" ]]; then
    [[ -f "openssl-${OPENSSL_VERSION}.tar.gz" ]] || \
        wget -q "https://www.openssl.org/source/openssl-${OPENSSL_VERSION}.tar.gz"
    rm -rf "openssl-${OPENSSL_VERSION}"
    tar xzf "openssl-${OPENSSL_VERSION}.tar.gz"
    cd "openssl-${OPENSSL_VERSION}"
    ./config --prefix="$SSL_PREFIX" --openssldir="$SSL_PREFIX" shared zlib
    make -j"$JOBS"
    make install_sw install_ssldirs
    cd "$BUILD_DIR"
fi
"$SSL_PREFIX/bin/openssl" version

# ---- 3. 编译 Python 3.10（静态 libpython，RUNPATH 指向自带 OpenSSL）----
echo "[3/5] 编译 Python $PY_VERSION ..."
[[ -f "Python-${PY_VERSION}.tgz" ]] || \
    wget -q "https://www.python.org/ftp/python/${PY_VERSION}/Python-${PY_VERSION}.tgz"
rm -rf "Python-${PY_VERSION}"
tar xzf "Python-${PY_VERSION}.tgz"
cd "Python-${PY_VERSION}"

# 不用 --enable-shared：静态 libpython 可免去运行时 LD_LIBRARY_PATH 依赖
./configure \
    --prefix="$PY_PREFIX/python" \
    --with-openssl="$SSL_PREFIX" \
    --with-openssl-rpath=auto \
    --enable-optimizations \
    LDFLAGS="-Wl,-rpath,$SSL_PREFIX/lib" \
    CPPFLAGS="-I$SSL_PREFIX/include"
make -j"$JOBS"
make altinstall

ln -sf "$PY_PREFIX/python/bin/python3.10" "$PY_PREFIX/python/bin/python3"
ln -sf "$PY_PREFIX/python/bin/pip3.10"    "$PY_PREFIX/python/bin/pip3" 2>/dev/null || true

# ---- 4. 自检 ----
echo "[4/5] 自检 ..."
"$PY_PREFIX/python/bin/python3.10" -V
"$PY_PREFIX/python/bin/python3.10" - <<'EOF'
import ssl, sqlite3, ctypes, lzma, bz2, zlib, hashlib, uuid, venv, ensurepip
print("  ✓ 关键模块齐全  OpenSSL:", ssl.OPENSSL_VERSION, " SQLite:", sqlite3.sqlite_version)
EOF

# ---- 5. 打包（顶层 python/ 与 ssl/）----
echo "[5/5] 打包 -> $OUT_TARBALL"
tar czf "$OUT_TARBALL" -C "$PY_PREFIX" python ssl
ls -lh "$OUT_TARBALL"

echo "=================================================================="
echo " 完成。接下来："
echo "   1) 备料离线依赖： bash deploy/centos7/fetch_offline_deps.sh"
echo "   2) 打包平台     ： python build_dist.py"
echo "   3) 目标机安装   ： sudo bash deploy/centos7/install_centos7.sh"
echo "=================================================================="
