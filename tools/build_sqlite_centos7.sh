#!/bin/bash
#
# 微舱 — CentOS 7 SQLite 升级脚本（离线可用）
#
# 原理：新版 SQLite 的 soname 仍是 libsqlite3.so.0，无需重编 Python，
#       编译安装到独立目录后通过 LD_LIBRARY_PATH 让平台的 Python 加载新版。
#
# 用法：
#   阶段 1（在【有网络的 CentOS 7】机器上）准备源码包：
#     ./build_sqlite_centos7.sh fetch
#     生成 sqlite-src/（源码包 + sha256 校验文件），整目录拷入内网
#
#   阶段 2（在【内网 CentOS 7】服务器上，root）：
#     sudo ./build_sqlite_centos7.sh install    # 编译安装并接入服务（默认重启服务）
#     RESTART_SERVICE=0 sudo .../install        # 不想自动重启时
#     sudo ./build_sqlite_centos7.sh rollback   # 回滚到系统旧版本
#
# 环境变量：
#   SQLITE_VERSION  默认 3460100（3.46.1）；如旧 gcc 编译失败可降级，如 3430000（3.43.0）
#   SQLITE_URL      源码包地址，默认 https://www.sqlite.org/2024/sqlite-autoconf-3460100.tar.gz
#   SQLITE_PREFIX   安装前缀，默认 /opt/sqlite3
#
# 依赖：gcc / make（内网环境先用 centos-rpms/install_rpms.sh 安装编译依赖）
#
set -euo pipefail

SQLITE_VERSION="${SQLITE_VERSION:-3460100}"
SQLITE_PREFIX="${SQLITE_PREFIX:-/opt/sqlite3}"
SQLITE_URL="${SQLITE_URL:-https://www.sqlite.org/2024/sqlite-autoconf-${SQLITE_VERSION}.tar.gz}"
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
SRC_DIR="${SCRIPT_DIR}/sqlite-src"
TARBALL="${SRC_DIR}/sqlite-autoconf-${SQLITE_VERSION}.tar.gz"

log_info() { echo -e "\033[0;32m[INFO]\033[0m $1"; }
log_warn() { echo -e "\033[0;33m[WARN]\033[0m $1"; }
log_error() { echo -e "\033[0;31m[ERROR]\033[0m $1"; }

# 找到平台实际使用的 Python：优先读 systemd 单元 ExecStart，其次 PATH
find_platform_python() {
    local unit="/etc/systemd/system/microcapsule.service"
    if [ -f "$unit" ]; then
        local exe
        exe=$(grep -oP '(?<=^ExecStart=)\S+' "$unit" 2>/dev/null | head -1)
        if [ -n "$exe" ] && [ -x "$exe" ]; then
            echo "$exe"
            return 0
        fi
    fi
    command -v python3 || true
}

cmd_fetch() {
    mkdir -p "$SRC_DIR"
    if [ -f "$TARBALL" ]; then
        log_info "源码包已存在: $TARBALL"
    else
        log_info "下载 $SQLITE_URL ..."
        if command -v curl >/dev/null 2>&1; then
            curl -fL -o "$TARBALL" "$SQLITE_URL"
        elif command -v wget >/dev/null 2>&1; then
            wget -O "$TARBALL" "$SQLITE_URL"
        else
            log_error "未找到 curl/wget，请手动下载到 $TARBALL"
            exit 1
        fi
    fi
    sha256sum "$TARBALL" > "${TARBALL}.sha256"
    log_info "下载完成，校验信息："
    cat "${TARBALL}.sha256"
    echo ""
    log_info "将 sqlite-src/ 整个目录与脚本拷贝到内网服务器，然后执行:"
    log_info "  sudo ./build_sqlite_centos7.sh install"
}

cmd_install() {
    [ "$(id -u)" -eq 0 ] || { log_error "请使用 sudo 运行"; exit 1; }
    [ -f "$TARBALL" ] || {
        log_error "未找到 $TARBALL"
        log_error "请先在有网络的机器执行: ./build_sqlite_centos7.sh fetch"
        exit 1
    }
    if [ -f "${TARBALL}.sha256" ]; then
        (cd "$SRC_DIR" && sha256sum -c "$(basename "${TARBALL}.sha256")") || {
            log_error "源码包校验失败，可能损坏，请重新 fetch"
            exit 1
        }
    fi
    command -v gcc >/dev/null 2>&1 || {
        log_error "未找到 gcc，请先执行: bash centos-rpms/install_rpms.sh"
        exit 1
    }
    command -v make >/dev/null 2>&1 || { log_error "未找到 make"; exit 1; }

    local build_dir
    build_dir=$(mktemp -d)
    trap 'rm -rf "$build_dir"' EXIT

    log_info "解压源码..."
    tar -xzf "$TARBALL" -C "$build_dir"
    local src_dir="${build_dir}/sqlite-autoconf-${SQLITE_VERSION}"
    cd "$src_dir"

    log_info "配置（前缀 $SQLITE_PREFIX）..."
    ./configure --prefix="$SQLITE_PREFIX" --disable-static --enable-shared CFLAGS="-O2"
    log_info "编译（可能需要几分钟）..."
    make -j"$(nproc 2>/dev/null || echo 1)"
    make install
    ldconfig "$SQLITE_PREFIX/lib" 2>/dev/null || true
    log_info "安装完成: $SQLITE_PREFIX"

    local py
    py=$(find_platform_python)
    if [ -n "$py" ]; then
        local v
        v=$(LD_LIBRARY_PATH="$SQLITE_PREFIX/lib" "$py" -c \
            "import sqlite3; print(sqlite3.sqlite_version)" 2>/dev/null || echo "?")
        log_info "平台 Python（$py）加载 SQLite 版本: $v"
    fi

    local unit="/etc/systemd/system/microcapsule.service"
    if [ -f "$unit" ]; then
        if ! grep -q "Environment=LD_LIBRARY_PATH=$SQLITE_PREFIX/lib" "$unit"; then
            sed -i "/^\[Service\]/a Environment=LD_LIBRARY_PATH=$SQLITE_PREFIX/lib" "$unit"
            systemctl daemon-reload
            log_info "已写入单元: Environment=LD_LIBRARY_PATH=$SQLITE_PREFIX/lib"
        else
            log_info "单元已包含 LD_LIBRARY_PATH 配置"
        fi
        if [ "${RESTART_SERVICE:-1}" = "1" ]; then
            systemctl restart microcapsule || {
                log_warn "服务重启失败，请手动检查: systemctl status microcapsule"
            }
            systemctl status microcapsule --no-pager 2>/dev/null | head -8 || true
        fi
    else
        log_warn "未找到 systemd 单元 $unit，请手工为平台的启动方式加入环境变量:"
        echo "  export LD_LIBRARY_PATH=$SQLITE_PREFIX/lib"
    fi
    log_info "完成。如需手动验证:"
    log_info "  LD_LIBRARY_PATH=$SQLITE_PREFIX/lib <python> -c 'import sqlite3; print(sqlite3.sqlite_version)'"
}

cmd_rollback() {
    [ "$(id -u)" -eq 0 ] || { log_error "请使用 sudo 运行"; exit 1; }
    local unit="/etc/systemd/system/microcapsule.service"
    if [ -f "$unit" ]; then
        if grep -q "Environment=LD_LIBRARY_PATH=$SQLITE_PREFIX/lib" "$unit"; then
            sed -i "\#^Environment=LD_LIBRARY_PATH=$SQLITE_PREFIX/lib#d" "$unit"
            systemctl daemon-reload
            log_info "已移除单元中的 LD_LIBRARY_PATH 配置"
            if [ "${RESTART_SERVICE:-1}" = "1" ]; then
                systemctl restart microcapsule || true
            fi
        else
            log_info "单元中没有该配置"
        fi
    fi
    local py
    py=$(find_platform_python)
    if [ -n "$py" ]; then
        log_info "当前 SQLite 版本: $($py -c 'import sqlite3; print(sqlite3.sqlite_version)' 2>/dev/null || echo '?')"
    fi
    log_info "回滚完成（$SQLITE_PREFIX 目录保留，如确认不再需要可手动删除）"
}

case "${1:-}" in
    fetch)   cmd_fetch ;;
    install) cmd_install ;;
    rollback) cmd_rollback ;;
    *)
        echo "用法: $0 {fetch|install|rollback}"
        echo ""
        echo "  fetch     在有网络的 CentOS 7 上准备 sqlite 源码包（生成 sqlite-src/）"
        echo "  install   在内网 CentOS 7 上编译安装到 ${SQLITE_PREFIX} 并接入服务"
        echo "  rollback  移除 LD_LIBRARY_PATH 配置，回退到系统旧版 SQLite"
        echo ""
        echo "环境变量: SQLITE_VERSION（默认 3460100）、SQLITE_URL、SQLITE_PREFIX、RESTART_SERVICE"
        exit 1
        ;;
esac
