#!/bin/bash
# ================================================================
# MicroCapsule — CentOS 7 一键安装脚本
#
# 用法:
#   bash tools/install_centos7.sh [--check-only]
# ================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
BASE_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
VENV_DIR="${VENV_DIR:-$BASE_DIR/venv}"

PIP_OPTS=""

echo "========================================="
echo " 微舱 MicroCapsule — CentOS 7 安装脚本"
echo "========================================="

# ---- 检测 glibc ----
check_glibc() {
    local version_str
    version_str=$(python3 -c "import ctypes; libc=ctypes.CDLL('libc.so.6'); func=libc.gnu_get_libc_version; func.restype=ctypes.c_char_p; print(func().decode())" 2>/dev/null || echo "unknown")

    echo "  [系统] glibc 版本: $version_str"

    # 提取主版本号和次版本号
    local major minor
    major=$(echo "$version_str" | cut -d. -f1)
    minor=$(echo "$version_str" | cut -d. -f2 | cut -d- -f1)

    if (( major < 2 )) || (( major == 2 && minor < 17 )); then
        echo "  [FAIL] glibc $version_str < 2.17，不支持"
        return 1
    fi

    if (( major == 2 && minor < 28 )); then
        echo "  [INFO] glibc $version_str < 2.28"
        echo "  [INFO] 将使用 manylinux2014/manylinux_2_17 兼容的 wheel"
        export IS_CENTOS7=1
    else
        echo "  [INFO] glibc >= 2.28，所有 wheel 可用"
        export IS_CENTOS7=0
    fi
    return 0
}

# ---- 创建/激活 venv ----
setup_venv() {
    if [ ! -d "$VENV_DIR" ]; then
        echo "  [INFO] 创建虚拟环境: $VENV_DIR"
        python3 -m venv "$VENV_DIR"
    fi
    echo "  [INFO] 激活虚拟环境"
    # shellcheck disable=SC1090
    source "$VENV_DIR/bin/activate"
    # 升级 pip
    if [ -f "$BASE_DIR/wheels/pip-26.1.2-py3-none-any.whl" ]; then
        pip install --no-index --find-links="$BASE_DIR/wheels" pip-26.1.2-py3-none-any.whl 2>/dev/null || \
        pip install --no-index pip-26.1.2-py3-none-any.whl -f "$BASE_DIR/wheels" 2>/dev/null || true
    fi
}

# ---- CentOS 7 专用安装 ----
install_centos7() {
    echo ""
    echo "  [=== 安装 CentOS 7 兼容的依赖 ===]"

    cd "$BASE_DIR"

    # ==============================================
    # CentOS 7 (glibc 2.17) 兼容的 wheel 组合
    # ==============================================
    # 这些 wheel 明确有 manylinux2014 / manylinux_2_17 标签

    WHEELS_DIR="$BASE_DIR/wheels"

    # 纯 Python wheel (无 C 扩展) — 直接安装
    PURE_WHEELS=(
        "$WHEELS_DIR/annotated_types"*.whl
        "$WHEELS_DIR/anyio"*.whl
        "$WHEELS_DIR/certifi"*.whl
        "$WHEELS_DIR/click"*.whl
        "$WHEELS_DIR/colorama"*.whl
        "$WHEELS_DIR/ecdsa"*.whl
        "$WHEELS_DIR/exceptiongroup"*.whl
        "$WHEELS_DIR/fastapi"*.whl
        "$WHEELS_DIR/h11"*.whl
        "$WHEELS_DIR/idna"*.whl
        "$WHEELS_DIR/mako"*.whl
        "$WHEELS_DIR/pip"*.whl
        "$WHEELS_DIR/pyasn1"*.whl
        "$WHEELS_DIR/pycparser"*.whl
        "$WHEELS_DIR/pydantic"*.whl
        "$WHEELS_DIR/python_dotenv"*.whl
        "$WHEELS_DIR/python_jose"*.whl
        "$WHEELS_DIR/python_multipart"*.whl
        "$WHEELS_DIR/requests"*.whl
        "$WHEELS_DIR/rsa"*.whl
        "$WHEELS_DIR/six"*.whl
        "$WHEELS_DIR/sniffio"*.whl
        "$WHEELS_DIR/starlette"*.whl
        "$WHEELS_DIR/typing_extensions"*.whl
        "$WHEELS_DIR/typing_inspection"*.whl
        "$WHEELS_DIR/urllib3"*.whl
    )

    # C 扩展 wheel — 需要验证 manylinux2014 兼容性
    # 这些 wheel 的版本明确兼容 glibc 2.17
    C_WHEELS=(
        "$WHEELS_DIR/cffi-2.0.0-cp310-cp310-manylinux2014"*.whl
        "$WHEELS_DIR/cryptography-41.0.7-cp37-abi3-manylinux2014"*.whl
        "$WHEELS_DIR/greenlet-2.0.2-cp310-cp310-manylinux_2_17"*.whl
        "$WHEELS_DIR/markupsafe-3.0.3-cp310-cp310-manylinux2014"*.whl
        "$WHEELS_DIR/pydantic_core-2.46.4-cp310-cp310-manylinux_2_17"*.whl
        "$WHEELS_DIR/pyyaml-6.0.3-cp310-cp310-manylinux2014"*.whl
        "$WHEELS_DIR/SQLAlchemy-2.0.27-cp310-cp310-manylinux_2_17"*.whl
        "$WHEELS_DIR/watchfiles-1.2.0-cp310-cp310-manylinux_2_17"*.whl
        "$WHEELS_DIR/alembic"*.whl
        "$WHEELS_DIR/charset_normalizer-3.4.7-cp310-cp310-manylinux2014"*.whl

        # uvloop — manylinux2014 兼容
        "$WHEELS_DIR/uvloop-0.22.1-cp310-cp310-manylinux2014"*.whl
    )

    # bcrypt >= 5.0.0 with manylinux2014 tag
    BCRYPT_WHEEL="$WHEELS_DIR/bcrypt-5.0.0-cp39-abi3-manylinux2014_x86_64.manylinux_2_17_x86_64.whl"

    echo "  [1/3] 安装纯 Python 包..."
    pip install "${PURE_WHEELS[@]}" $PIP_OPTS 2>&1 | tail -3

    echo "  [2/3] 安装 C 扩展包（manylinux2014 兼容）..."
    pip install "${C_WHEELS[@]}" $PIP_OPTS 2>&1 | tail -3

    if [ -f "$BCRYPT_WHEEL" ]; then
        echo "  [2b/3] 安装 bcrypt 5.0.0 (manylinux2014 兼容)..."
        pip install "$BCRYPT_WHEEL" $PIP_OPTS 2>&1 | tail -3
    else
        echo "  [WARN] bcrypt-5.0.0 manylinux2014 wheel 不存在，尝试从 PyPI 安装..."
        pip install 'bcrypt>=5.0.0' $PIP_OPTS 2>&1 | tail -3
    fi

    echo "  [3/3] 安装 uvicorn (无 [standard] extra)..."
    pip install "$WHEELS_DIR/uvicorn"*.whl $PIP_OPTS 2>&1 | tail -3

    echo ""
    echo "  [完成] 依赖安装完成"
}

# ---- 验证 ----
verify_install() {
    echo ""
    echo "  [=== 验证安装 ===]"
    cd "$BASE_DIR"

    # 验证关键模块
    python3 -c "
import importlib, sys
failures = []
for mod_name in ['fastapi', 'uvicorn', 'sqlalchemy', 'bcrypt', 'cryptography', 'jose']:
    try:
        importlib.import_module(mod_name)
        mod = sys.modules[mod_name]
        ver = getattr(mod, '__version__', getattr(mod, 'VERSION', '?'))
        print(f'  [OK] {mod_name} ({ver})')
    except Exception as e:
        print(f'  [FAIL] {mod_name}: {e}')
        failures.append(mod_name)
if failures:
    print(f'  [!] {len(failures)} 个模块加载失败: {failures}')
    exit(1)
" 2>&1

    echo "  [PASS] 所有核心模块加载成功"
}

# ---- 运行诊断 ----
run_diagnostic() {
    echo ""
    echo "  [=== 运行兼容性诊断 ===]"
    cd "$BASE_DIR"
    python3 tools/check_centos7.py
}

# ---- 配置初始化 ----
setup_config() {
    cd "$BASE_DIR"
    if [ ! -f config.ini ]; then
        echo "  [INFO] 创建 config.ini（从模板）"
        cp config.ini.example config.ini
    else
        echo "  [INFO] config.ini 已存在，跳过"
    fi
}

# ---- 主流程 ----
main() {
    cd "$BASE_DIR"

    # 检查 Python
    if ! command -v python3 &>/dev/null; then
        echo "[ERROR] python3 未找到，请先安装 Python 3.10+"
        echo "  参考: DEPLOY.md 中 \"安装 Python 3.10\" 章节"
        exit 1
    fi

    check_glibc
    setup_venv

    if [ "${1:-}" = "--check-only" ]; then
        run_diagnostic
        exit $?
    fi

    install_centos7
    verify_install
    setup_config
    run_diagnostic

    echo ""
    echo "========================================="
    echo " 安装完成！启动方式："
    echo "========================================="
    echo ""
    echo "  cd $BASE_DIR"
    echo "  source $VENV_DIR/bin/activate"
    echo "  uvicorn app.main:app --host 0.0.0.0 --port 8080"
    echo ""
    echo " 首次启动会自动："
    echo "  - 创建 logs/ data/ uploads/ apps/ 目录"
    echo "  - 初始化 SQLite 数据库"
    echo "  - 创建默认管理员: admin / admin123"
    echo ""
    echo " 默认管理员密码为 admin123，首次登录后请立即修改。"
    echo "========================================="
}

main "$@"
