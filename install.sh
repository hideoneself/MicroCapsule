#!/bin/bash
#
# 微舱（MicroCapsule）离线微应用托管平台 — 一键部署脚本
#
# 用法: sudo bash install.sh
# 环境: Ubuntu 22.04 Server LTS (纯内网)
#
set -euo pipefail
INSTALL_DIR="/opt/microcapsule"
PLATFORM_USER="micro"
PLATFORM_GROUP="micro"
SERVICE_NAME="microcapsule"
PYTHON_BIN="/usr/bin/python3"
PACKAGE_NAME="platform_dist.tar.gz"
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
# 颜色
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
CYAN='\033[0;36m'
NC='\033[0m'
log_info()  { echo -e "${GREEN}[INFO]${NC} $1"; }
log_warn()  { echo -e "${YELLOW}[WARN]${NC} $1"; }
log_error() { echo -e "${RED}[ERROR]${NC} $1"; }
log_step()  { echo -e "${CYAN}[STEP]${NC} $1"; }
# ---- 检查运行环境 ----
log_step "检查运行环境..."
if [ "$(id -u)" -ne 0 ]; then
    log_error "请使用 sudo 运行此安装脚本"
    exit 1
fi
# 检查 Ubuntu 版本（建议 22.04，允许 20.04 及以上）
if [ -f /etc/os-release ]; then
    . /etc/os-release
    log_info "操作系统: $PRETTY_NAME"
    if [ -n "${VERSION_ID:-}" ]; then
        OS_MAJOR=$(echo "$VERSION_ID" | cut -d. -f1)
        if [ "$OS_MAJOR" -lt 20 ]; then
            log_error "不支持此系统版本，需要 Ubuntu 20.04 或更高"
            exit 1
        fi
    fi
else
    log_warn "无法检测操作系统版本，继续安装..."
fi
# 检查 Python 版本（>=3.10）
if ! command -v $PYTHON_BIN &>/dev/null; then
    log_error "未找到 $PYTHON_BIN，请先安装 Python 3.10+"
    log_info  "  安装命令: sudo apt update && sudo apt install -y python3 python3-pip python3-venv"
    exit 1
fi
PY_VERSION=$($PYTHON_BIN -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>/dev/null || echo "0.0")
PY_MAJOR=$(echo "$PY_VERSION" | cut -d. -f1)
PY_MINOR=$(echo "$PY_VERSION" | cut -d. -f2)
if [ "$PY_MAJOR" -lt 3 ] || { [ "$PY_MAJOR" -eq 3 ] && [ "$PY_MINOR" -lt 10 ]; }; then
    log_error "Python 版本过低 ($PY_VERSION)，需要 Python 3.10+"
    exit 1
fi
log_info "Python 版本: $PY_VERSION"
if [ ! -f "$PACKAGE_NAME" ]; then
    log_error "未找到分发包 ${PACKAGE_NAME}，请将安装包与此脚本置于同一目录"
    exit 1
fi
# ---- 1. 创建系统用户 ----
log_step "创建系统用户 ${PLATFORM_USER}..."
if ! id -u ${PLATFORM_USER} &>/dev/null; then
    useradd --system --no-create-home --shell /usr/sbin/nologin ${PLATFORM_USER}
    log_info "用户 ${PLATFORM_USER} 已创建"
else
    log_info "用户 ${PLATFORM_USER} 已存在"
fi
# ---- 2. 解压安装包 ----
log_step "解压 ${PACKAGE_NAME} 到 ${INSTALL_DIR}..."
mkdir -p ${INSTALL_DIR}
# 备份现有数据目录（若存在）
if [ -d "${INSTALL_DIR}/data" ] && [ "$(ls -A ${INSTALL_DIR}/data 2>/dev/null)" ]; then
    BACKUP_TS=$(date +%Y%m%d%H%M%S)
    log_warn "检测到已有数据，备份到 ${INSTALL_DIR}/data.bak.${BACKUP_TS}"
    cp -r ${INSTALL_DIR}/data ${INSTALL_DIR}/data.bak.${BACKUP_TS}
fi
tar -xzf ${PACKAGE_NAME} -C ${INSTALL_DIR} --strip-components=1 || true
# 兼容：若包内顶层是 backend/，strip 1 后内容应直接在 INSTALL_DIR
if [ -d "${INSTALL_DIR}/backend" ] && [ ! -f "${INSTALL_DIR}/requirements.txt" ]; then
    # 包结构为 platform_dist.tar.gz/backend/...，解压后在 INSTALL_DIR/backend
    cp -rf ${INSTALL_DIR}/backend/* ${INSTALL_DIR}/ 2>/dev/null || true
    cp -rf ${INSTALL_DIR}/backend/.* ${INSTALL_DIR}/ 2>/dev/null || true
fi
# 确保 config.ini 存在（模板不含密钥，首次启动自动生成随机 secret_key）
if [ ! -f "${INSTALL_DIR}/config.ini" ] && [ -f "${INSTALL_DIR}/config.ini.example" ]; then
    cp ${INSTALL_DIR}/config.ini.example ${INSTALL_DIR}/config.ini
    log_info "已从模板生成 config.ini"
fi
# ---- 3. 创建必要目录 ----
log_step "创建数据目录..."
mkdir -p ${INSTALL_DIR}/data ${INSTALL_DIR}/apps ${INSTALL_DIR}/uploads ${INSTALL_DIR}/logs
# ---- 4. 安装 Python 依赖（离线 Wheel 缓存） ----
log_step "安装平台核心依赖..."
WHEEL_DIR="${INSTALL_DIR}/wheels"
cd ${INSTALL_DIR}

# 检查 pip 是否可用，不可用时自动安装
if ! ${PYTHON_BIN} -m pip --version >/dev/null 2>&1; then
    PIP_INSTALLED=0
    # 1) 离线 wheel 自举（无需网络，利用 wheels/pip-*.whl）
    if [ -d "${WHEEL_DIR}" ]; then
        PIP_WHEEL=$(ls ${WHEEL_DIR}/pip-*.whl 2>/dev/null | head -1 || true)
        if [ -n "${PIP_WHEEL}" ] && [ -f "${PIP_WHEEL}" ]; then
            log_info "发现离线 pip wheel: $(basename ${PIP_WHEEL})，尝试自举安装..."
            if PYTHONPATH="${PIP_WHEEL}" ${PYTHON_BIN} -m pip install \
                --no-index --find-links="${WHEEL_DIR}" "${PIP_WHEEL}" --quiet 2>/dev/null; then
                PIP_INSTALLED=1
                log_info "pip 已通过离线 wheel 自举安装"
            else
                log_warn "离线 pip 自举失败，继续尝试其他方式..."
            fi
        fi
    fi
    # 2) ensurepip
    if [ "${PIP_INSTALLED}" -eq 0 ] && ${PYTHON_BIN} -m ensurepip --upgrade --quiet 2>/dev/null; then
        PIP_INSTALLED=1
        log_info "pip 已通过 ensurepip 安装"
    fi
    # 3) apt（若软件源索引过期，先 apt-get update 再重试）
    if [ "${PIP_INSTALLED}" -eq 0 ]; then
        log_warn "尝试通过 apt 安装 python3-pip..."
        apt-get install -y -qq python3-pip 2>/dev/null && {
            PIP_INSTALLED=1
            log_info "pip 已通过 apt 安装"
        }
    fi
    if [ "${PIP_INSTALLED}" -eq 0 ]; then
        log_error "pip 安装失败，请手动执行: sudo apt-get update && sudo apt install -y python3-pip"
        exit 1
    fi
fi
if [ ! -f "requirements.txt" ]; then
    log_error "未找到 requirements.txt，分发包可能不完整"
    exit 1
fi
if [ -d "${WHEEL_DIR}" ] && [ "$(ls -A ${WHEEL_DIR}/*.whl 2>/dev/null)" ]; then
    ${PYTHON_BIN} -m pip install --no-index \
        --find-links=${WHEEL_DIR} \
        -r requirements.txt \
        --quiet
    log_info "离线依赖安装完成"
else
    log_warn "未找到离线 Wheel 缓存，尝试在线安装..."
    ${PYTHON_BIN} -m pip install -r requirements.txt --quiet
fi
# ---- 5. 配置数据库（首次初始化） ----
log_step "初始化数据库..."
cd ${INSTALL_DIR}
${PYTHON_BIN} -c "
from app.database import init_db
init_db()
print('数据库初始化完成')
"
# ---- 6. 创建管理员用户（首次安装） ----
log_step "创建默认管理员用户..."
${PYTHON_BIN} -c "
from sqlalchemy.orm import sessionmaker
from app.database import engine
from app.models.user import User
Session = sessionmaker(bind=engine)
db = Session()
admin = db.query(User).filter(User.username == 'admin').first()
if not admin:
    admin = User(username='admin', role='admin', display_name='系统管理员', password_changed=False)
    admin.set_password('admin123')
    db.add(admin)
    db.commit()
    print('默认管理员: admin / admin123  (首次登录需强制修改密码)')
else:
    print('管理员用户已存在')
db.close()
"
# ---- 7. 配置 Systemd 服务 ----
log_step "配置 Systemd 守护进程..."
if [ "${ENABLE_APP_USER_ISOLATION:-0}" = "1" ]; then
    log_info "隔离模式：创建沙箱运行用户 microapps..."
    if ! id -u microapps &>/dev/null; then
        useradd --system --no-create-home --shell /usr/sbin/nologin microapps
        log_info "用户 microapps 已创建"
    else
        log_info "用户 microapps 已存在"
    fi
    # 平台用户加入 microapps 组，以便调整应用目录属组
    usermod -aG microapps ${PLATFORM_USER}
    # 授权平台用户以 microapps 身份执行 setpriv（用于启动微应用子进程）
    mkdir -p /etc/sudoers.d
    printf '%s ALL=(microapps) NOPASSWD: /usr/bin/setpriv\n' "${PLATFORM_USER}" \
        > /etc/sudoers.d/microcapsule-apps
    chmod 440 /etc/sudoers.d/microcapsule-apps
    if ! visudo -c >/dev/null 2>&1; then
        log_warn "sudoers 配置校验失败，已回退：不启用沙箱用户隔离"
        rm -f /etc/sudoers.d/microcapsule-apps
    fi
fi
cat > /etc/systemd/system/${SERVICE_NAME}.service <<EOF
[Unit]
Description=微舱（MicroCapsule）离线微应用托管平台
After=network.target
[Service]
Type=simple
User=${PLATFORM_USER}
Group=${PLATFORM_GROUP}
WorkingDirectory=${INSTALL_DIR}
ExecStart=${PYTHON_BIN} -m uvicorn app.main:app --host 0.0.0.0 --port 8080
# Restart=always：SIGTERM 等"干净退出"也会被拉起，
# 保证管理员重启接口的兜底与崩溃自动恢复都生效；显式 systemctl stop 不受影响。
Restart=always
RestartSec=5
# 启动后等待 /healthz 就绪（失败将标记单元为 failed，便于及时发现异常）
ExecStartPost=${PYTHON_BIN} ${INSTALL_DIR}/tools/healthcheck.py
# Delegate=yes：允许平台在自身 cgroup 下为每个微应用创建子 cgroup，
# 实现内存限制（memory.max）与整组终止（cgroup.kill）。
Delegate=yes
TimeoutStopSec=60
# 安全限制
NoNewPrivileges=true
ProtectSystem=false
MemoryMax=2G
[Install]
WantedBy=multi-user.target
EOF
# ---- 8. 设置权限 ----
log_step "设置目录权限..."
chown -R ${PLATFORM_USER}:${PLATFORM_GROUP} ${INSTALL_DIR}
chmod -R 750 ${INSTALL_DIR}
chmod -R 770 ${INSTALL_DIR}/data ${INSTALL_DIR}/apps ${INSTALL_DIR}/uploads ${INSTALL_DIR}/logs
# 微应用子进程需要可执行 venv 中的 python
find ${INSTALL_DIR}/apps -type d -name venv -exec chmod -R 770 {} \; 2>/dev/null || true
if [ "${ENABLE_APP_USER_ISOLATION:-0}" = "1" ]; then
    # 沙箱用户需能穿越 INSTALL_DIR 与 apps/ 到达应用目录（apps/ 属组 micro 且默认 770，
    # microapps 不属于 micro 组，必须额外给 apps/ 加“其他用户可执行(穿越)”权限，
    # 否则以绝对路径执行 venv/bin/python 时会 EACCES）
    chmod 711 ${INSTALL_DIR}
    chmod 711 ${INSTALL_DIR}/apps
    chmod 600 ${INSTALL_DIR}/config.ini
    # 写入 sandbox_user 配置（若尚未写入）
    if ! grep -q "^sandbox_user" ${INSTALL_DIR}/config.ini 2>/dev/null; then
        sed -i '/^\[security\]/a sandbox_user = microapps' ${INSTALL_DIR}/config.ini 2>/dev/null || true
    fi
    log_info "已启用微应用沙箱用户隔离（运行用户: microapps）"
else
    # 默认模式也收紧密钥文件权限
    chmod 600 ${INSTALL_DIR}/config.ini 2>/dev/null || true
fi

# ---- 容器沙箱（bubblewrap，rootless）----
if [ "${ENABLE_CONTAINER_SANDBOX:-0}" = "1" ]; then
    log_step "启用容器沙箱（bubblewrap）..."
    if ! command -v bwrap >/dev/null 2>&1; then
        if ls "${SCRIPT_DIR}/runtime-debs"/bubblewrap*.deb >/dev/null 2>&1; then
            log_info "从离线包安装 bubblewrap..."
            dpkg -i "${SCRIPT_DIR}/runtime-debs"/bubblewrap*.deb 2>/dev/null \
                || apt-get install -y -f -qq
        else
            log_info "尝试通过 apt 安装 bubblewrap（离线环境请先用 tools/prepare_offline_runtime.sh 准备 runtime-debs/）..."
            apt-get install -y -qq bubblewrap 2>/dev/null || {
                log_warn "bubblewrap 安装失败，容器沙箱未启用，将使用进程级沙箱"
            }
        fi
    fi
    if command -v bwrap >/dev/null 2>&1; then
        if ! grep -q "^container_runtime" ${INSTALL_DIR}/config.ini 2>/dev/null; then
            sed -i '/^\[security\]/a container_runtime = bwrap' ${INSTALL_DIR}/config.ini 2>/dev/null || true
        fi
        # 容器模式下平台根目录需可被应用穿越（目录本身以 tmpfs 覆盖，数据仍不可见）
        chmod 711 ${INSTALL_DIR}
        log_info "已启用容器沙箱（container_runtime=bwrap）"
    else
        log_warn "未检测到 bwrap，保持进程级沙箱（可稍后安装并设置 container_runtime=bwrap）"
    fi
fi
# ---- 9. 清理旧日志（避免权限残留问题） ----
log_step "清理旧日志文件..."
rm -f ${INSTALL_DIR}/logs/platform.log 2>/dev/null || true

# ---- 10. 启动服务 ----
log_step "启动平台服务..."
systemctl daemon-reload
systemctl enable ${SERVICE_NAME}
systemctl restart ${SERVICE_NAME}
sleep 3
if systemctl is-active --quiet ${SERVICE_NAME}; then
    SERVER_IP=$(hostname -I | awk '{print $1}')
    echo ""
    echo -e "${GREEN}========================================================${NC}"
    echo -e "${GREEN}  ✅ 微舱（MicroCapsule）平台部署成功！${NC}"
    echo -e "${GREEN}========================================================${NC}"
    echo -e "  访问地址:  ${CYAN}http://${SERVER_IP}:8080${NC}"
    echo -e "  管理员:    ${YELLOW}admin / admin123${NC}"
    echo ""
    echo -e "  ${RED}⚠️  安全提醒（请立即处理）：${NC}"
    echo -e "    1. 首次登录后会强制修改默认密码"
    echo -e "    2. 检查 ${INSTALL_DIR}/config.ini 中 secret_key 已自动生成"
    echo -e "    3. 如需开放公网访问，请配置反向代理与防火墙"
    echo ""
    echo -e "  常用命令:"
    echo -e "    查看状态:  systemctl status ${SERVICE_NAME}"
    echo -e "    查看日志:  journalctl -u ${SERVICE_NAME} -f"
    echo -e "    重启服务:  systemctl restart ${SERVICE_NAME}"
    echo -e "    卸载平台:  sudo bash uninstall.sh"
    echo -e "${GREEN}========================================================${NC}"
else
    log_error "服务启动失败，请检查日志: journalctl -u ${SERVICE_NAME} -n 50"
    exit 1
fi
