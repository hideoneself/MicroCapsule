#!/usr/bin/env bash
#
# 微舱（MicroCapsule）CentOS 7 离线安装脚本
# ==================================================================
# 直接使用【预编译好的 Python 3.10 包】部署，无需在目标机编译，
# 避开 CentOS 7 上源码编译 Python 的各种未知报错。
#
# 用法（在解压出的 backend/ 目录下执行）：
#   sudo bash deploy/centos7/install_centos7.sh
#
# 可用环境变量覆盖：
#   INSTALL_DIR   平台安装根目录（默认 /opt/microcapsule）
#   PY_TARBALL    Python 预编译包路径（默认 backend/python310_prebuilt.tar.gz）
#   SERVICE_USER  运行服务的系统用户（默认 microcapsule）
#   PORT          监听端口（默认 8080）
#   SKIP_DEP_CHECK=1  跳过离线依赖兼容性预检
#
# ⚠ 重要：预编译包的前缀在编译期被写死为 /opt/microcapsule-build
#         （pip 的 shebang 与 _ssl.so 的 RUNPATH 都指向它），
#         因此必须解压到该固定路径，不能改到别处，否则 pip 与 ssl 会失效。
#
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SRC_BACKEND="$(cd "$SCRIPT_DIR/../.." && pwd)"

INSTALL_DIR="${INSTALL_DIR:-/opt/microcapsule}"
BACKEND_DIR="$INSTALL_DIR/backend"
# 预编译包写死的前缀，不可更改
PY_ROOT="/opt/microcapsule-build"
PY_BIN="$PY_ROOT/python/bin/python3.10"
PY_TARBALL="${PY_TARBALL:-$SRC_BACKEND/python310_prebuilt.tar.gz}"
SERVICE_NAME="${SERVICE_NAME:-microcapsule}"
SERVICE_USER="${SERVICE_USER:-microcapsule}"
PORT="${PORT:-8080}"
SKIP_DEP_CHECK="${SKIP_DEP_CHECK:-0}"

echo "=================================================================="
echo " 微舱 CentOS 7 离线安装（使用预编译 Python 3.10）"
echo " 安装目录   : $BACKEND_DIR"
echo " Python 前缀: $PY_ROOT  （编译期写死，固定不可改）"
echo " 端口       : $PORT     服务用户: $SERVICE_USER"
echo "=================================================================="

[[ $EUID -eq 0 ]] || { echo "请用 root 运行"; exit 1; }

fail() { echo; echo "✗ $*"; exit 1; }

# ---- 0. 系统库预检（预编译 Python 依赖这些 CentOS 7 自带库）----
echo
echo "[1/7] 系统库预检 ..."
declare -A LIB2PKG=(
    [libffi.so.6]=libffi            [libreadline.so.6]=readline
    [libncursesw.so.5]=ncurses-libs [libtinfo.so.5]=ncurses-libs
    [libpanelw.so.5]=ncurses-libs   [libbz2.so.1]=bzip2-libs
    [liblzma.so.5]=xz-libs          [libsqlite3.so.0]=sqlite
    [libgdbm.so.4]=gdbm             [libexpat.so.1]=expat
    [libz.so.1]=zlib                [libuuid.so.1]=libuuid
)
MISSING_PKGS=""
for lib in "${!LIB2PKG[@]}"; do
    if ! ldconfig -p 2>/dev/null | grep -q "$lib"; then
        echo "   缺失: $lib  (rpm: ${LIB2PKG[$lib]})"
        MISSING_PKGS="$MISSING_PKGS ${LIB2PKG[$lib]}"
    fi
done
if [[ -n "$MISSING_PKGS" ]]; then
    UNIQ=$(echo "$MISSING_PKGS" | tr ' ' '\n' | sort -u | tr '\n' ' ')
    echo "   尝试安装:$UNIQ"
    # 内网无外网 yum 源时，需提前配置本地/光盘源
    yum -y install $UNIQ 2>/dev/null || {
        echo
        echo "   ⚠ 自动安装失败（内网无可用 yum 源）。请手动安装以下 rpm 后重跑："
        echo "     $UNIQ"
        echo "     （可从 CentOS 7 安装光盘 Packages/ 目录取得）"
        exit 1
    }
    ldconfig
else
    echo "   ✓ 所需系统库齐全"
fi

# ---- 1. 部署预编译 Python ----
echo
echo "[2/7] 部署预编译 Python 3.10 ..."
if [[ -x "$PY_BIN" ]]; then
    echo "   已存在: $PY_BIN"
else
    [[ -f "$PY_TARBALL" ]] || fail "未找到 Python 预编译包: $PY_TARBALL
     请把 python310_prebuilt.tar.gz 放到 backend/ 目录下，或用 PY_TARBALL= 指定路径。"
    mkdir -p "$PY_ROOT"
    tar xzf "$PY_TARBALL" -C "$PY_ROOT" || fail "解压 Python 预编译包失败"
    [[ -x "$PY_BIN" ]] || fail "解压后未找到 $PY_BIN，包结构可能不符（应含 python/ 与 ssl/ 两个顶层目录）"
fi

# 自检：版本 + ssl + sqlite3（ssl 依赖包内自带的 OpenSSL 1.1，靠 RUNPATH 定位）
echo "   $("$PY_BIN" -V 2>&1)"
"$PY_BIN" - <<'EOF' || { echo "   ✗ Python 自检失败"; exit 1; }
import ssl, sqlite3, ctypes, zlib, lzma, bz2, hashlib, uuid, venv, ensurepip
print("   ✓ 自检通过  OpenSSL:", ssl.OPENSSL_VERSION, " SQLite:", sqlite3.sqlite_version)
EOF

# ---- 2. 离线依赖兼容性预检 ----
if [[ "$SKIP_DEP_CHECK" != "1" && -f "$SCRIPT_DIR/check_offline_deps.py" ]]; then
    echo
    echo "[3/7] 离线依赖兼容性预检 ..."
    if ! "$PY_BIN" "$SCRIPT_DIR/check_offline_deps.py" >/tmp/mc_depcheck.log 2>&1; then
        echo "   ✗ 存在 CentOS 7 不兼容的依赖，安装中止："
        sed -n '/阻断项/,$p' /tmp/mc_depcheck.log | head -20
        echo
        echo "   完整报告: /tmp/mc_depcheck.log"
        echo "   请在联网机器上执行 deploy/centos7/fetch_offline_deps.sh 重新备料，"
        echo "   或用 SKIP_DEP_CHECK=1 强行继续（不推荐）。"
        exit 1
    fi
    echo "   ✓ 全部依赖可在 CentOS 7 离线安装"
else
    echo
    echo "[3/7] 跳过依赖预检"
fi

# ---- 3. 拷贝平台代码 ----
echo
echo "[4/7] 部署平台代码到 $BACKEND_DIR ..."
mkdir -p "$BACKEND_DIR"
if [[ "$SRC_BACKEND" != "$BACKEND_DIR" ]]; then
    KEEP_CONF=""
    [[ -f "$BACKEND_DIR/config.ini" ]] && { KEEP_CONF=$(mktemp); cp "$BACKEND_DIR/config.ini" "$KEEP_CONF"; }
    cp -a "$SRC_BACKEND/." "$BACKEND_DIR/"
    [[ -n "$KEEP_CONF" ]] && { cp "$KEEP_CONF" "$BACKEND_DIR/config.ini"; rm -f "$KEEP_CONF"; echo "   已保留原有 config.ini"; }
fi
[[ -f "$BACKEND_DIR/config.ini" ]] || cp "$BACKEND_DIR/config.ini.example" "$BACKEND_DIR/config.ini"

# ---- 4. 创建 venv 并离线安装依赖 ----
echo
echo "[5/7] 创建 venv 并离线安装平台依赖 ..."
[[ -d "$BACKEND_DIR/venv" ]] && rm -rf "$BACKEND_DIR/venv"
"$PY_BIN" -m venv "$BACKEND_DIR/venv" || fail "venv 创建失败"
if [[ -d "$BACKEND_DIR/wheels" ]]; then
    "$BACKEND_DIR/venv/bin/pip" install -q --no-index --find-links "$BACKEND_DIR/wheels" \
        --upgrade pip 2>/dev/null || true
    "$BACKEND_DIR/venv/bin/pip" install --no-index --find-links "$BACKEND_DIR/wheels" \
        -r "$BACKEND_DIR/requirements.txt" || fail "平台依赖离线安装失败"
    echo "   ✓ 平台依赖安装完成"
else
    fail "未找到 wheels/ 目录，内网离线环境无法安装依赖"
fi

# 导入自检
"$BACKEND_DIR/venv/bin/python" -c "
import fastapi, uvicorn, sqlalchemy, alembic, jose, bcrypt, requests
print('   ✓ 关键依赖导入正常  fastapi', fastapi.__version__, '/ sqlalchemy', sqlalchemy.__version__)
" || fail "依赖导入自检失败"

# ---- 5. 服务用户与权限 ----
echo
echo "[6/7] 配置服务用户、权限与 systemd ..."
id "$SERVICE_USER" >/dev/null 2>&1 || useradd -r -s /sbin/nologin -d "$INSTALL_DIR" "$SERVICE_USER"
mkdir -p "$BACKEND_DIR"/{data,logs,uploads,apps}
chown -R "$SERVICE_USER":"$SERVICE_USER" "$INSTALL_DIR"
# 预编译 Python 需要对服务用户可读可执行
chmod -R a+rX "$PY_ROOT"
chmod +x "$BACKEND_DIR"/deploy/*.sh "$BACKEND_DIR"/deploy/centos7/*.sh 2>/dev/null || true

if command -v getenforce >/dev/null 2>&1 && [[ "$(getenforce)" != "Disabled" ]]; then
    echo "   SELinux=$(getenforce)，恢复文件上下文 ..."
    command -v restorecon >/dev/null 2>&1 && { restorecon -R "$INSTALL_DIR" || true; restorecon -R "$PY_ROOT" || true; }
fi

cat > "/etc/systemd/system/${SERVICE_NAME}.service" <<EOF
[Unit]
Description=MicroCapsule 离线微应用托管平台
After=network.target

[Service]
Type=simple
User=$SERVICE_USER
Group=$SERVICE_USER
WorkingDirectory=$BACKEND_DIR
ExecStart=$BACKEND_DIR/venv/bin/python -m uvicorn app.main:app --host 0.0.0.0 --port $PORT
Restart=on-failure
RestartSec=5
KillMode=mixed
TimeoutStopSec=30

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable "$SERVICE_NAME" >/dev/null 2>&1
systemctl restart "$SERVICE_NAME"

# ---- 6. 防火墙 + 启动校验 ----
echo
echo "[7/7] 配置防火墙并校验启动 ..."
if systemctl is-active firewalld >/dev/null 2>&1; then
    firewall-cmd --permanent --add-port="${PORT}/tcp" >/dev/null && firewall-cmd --reload >/dev/null
    echo "   firewalld 已开放 ${PORT}/tcp"
else
    echo "   firewalld 未运行，跳过（如用 iptables 请手动放行 ${PORT}/tcp）"
fi

sleep 4
if systemctl is-active "$SERVICE_NAME" >/dev/null 2>&1; then
    echo "   ✓ 服务已启动"
else
    echo "   ✗ 服务未能启动，请查看： journalctl -u $SERVICE_NAME -n 50"
    exit 1
fi

echo
echo "=================================================================="
echo " 安装完成！"
echo "   访问地址 : http://<服务器IP>:${PORT}"
echo "   默认账号 : admin / admin123   （首次登录请立即改密）"
echo "   服务状态 : systemctl status $SERVICE_NAME"
echo "   平台日志 : $BACKEND_DIR/logs/platform.log  （按日切分，保留30天）"
echo "=================================================================="
