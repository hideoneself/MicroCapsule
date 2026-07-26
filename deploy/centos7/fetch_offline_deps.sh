#!/usr/bin/env bash
#
# 拉取 CentOS 7 可用的离线依赖（平台 + 所有微应用插件）
# ==================================================================
# 在【任意一台联网机器】上运行即可（不要求是 CentOS 7）：脚本通过 pip 的
# 平台标签参数，强制只下载 CentOS 7（glibc 2.17 / CPython 3.10 / x86_64）
# 能安装的 wheel。
#
# 为什么必须这样做：
#   直接在 Ubuntu/macOS 上 `pip download` 会拿到本机适用的 manylinux_2_28 /
#   2_34 等新标签 wheel，这些在 CentOS 7（glibc 2.17）上**装不上**。内网离线
#   环境无法临时补包，必须在出库前就锁定兼容版本。
#
# 用法：
#   bash deploy/centos7/fetch_offline_deps.sh              # 平台 + 全部微应用
#   bash deploy/centos7/fetch_offline_deps.sh --platform   # 仅平台依赖
#   bash deploy/centos7/fetch_offline_deps.sh --apps       # 仅微应用插件依赖
#
# 完成后会自动运行 check_offline_deps.py 复检。
#
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BACKEND_DIR="$(cd "$SCRIPT_DIR/../.." && pwd)"

PYBIN="${PYBIN:-python3}"
TARGET_PY="${TARGET_PY:-310}"
ARCH="${ARCH:-x86_64}"
# CentOS 7 版本约束文件（钉住已知会踩坑的包，避免解析到 glibc>=2.24 的 wheel）
CONSTRAINTS="${CONSTRAINTS:-$SCRIPT_DIR/constraints-centos7.txt}"

DO_PLATFORM=1
DO_APPS=1
case "${1:-}" in
    --platform) DO_APPS=0 ;;
    --apps)     DO_PLATFORM=0 ;;
    "")         ;;
    *) echo "未知参数: $1"; exit 1 ;;
esac

# CentOS 7 可接受的平台标签集合（glibc <= 2.17）
PLATFORM_TAGS=(
    --platform "manylinux2014_${ARCH}"
    --platform "manylinux_2_17_${ARCH}"
    --platform "manylinux2010_${ARCH}"
    --platform "manylinux1_${ARCH}"
)

CONSTRAINT_ARGS=()
if [[ -f "$CONSTRAINTS" ]]; then
    CONSTRAINT_ARGS=(-c "$CONSTRAINTS")
fi

echo "=================================================================="
echo " 拉取 CentOS 7 兼容离线依赖"
echo " 目标: CPython $TARGET_PY / $ARCH / glibc<=2.17"
echo " pip : $($PYBIN -m pip --version 2>/dev/null | head -1)"
if [[ ${#CONSTRAINT_ARGS[@]} -gt 0 ]]; then
    echo " 约束: $CONSTRAINTS"
else
    echo " 约束: （未找到 constraints-centos7.txt，将由 pip 自行回溯选版）"
fi
echo "=================================================================="

# 多个 --platform 需要 pip >= 22；过老的 pip 会静默只用最后一个
PIP_VER="$("$PYBIN" -m pip --version 2>/dev/null | awk '{print $2}' | cut -d. -f1)"
if [[ -n "$PIP_VER" && "$PIP_VER" -lt 22 ]]; then
    echo
    echo "⚠ 当前 pip 主版本为 $PIP_VER，对多个 --platform 支持不完整。"
    echo "  请先升级： $PYBIN -m pip install --upgrade pip"
    exit 1
fi

download() {
    local req="$1" dest="$2" label="$3"
    [[ -f "$req" ]] || { echo "  跳过 $label：未找到 $req"; return 0; }
    echo
    echo "── $label"
    echo "   requirements: $req"
    echo "   输出目录    : $dest"
    mkdir -p "$dest"

    # --only-binary=:all: 是使用 --platform 的前提；同时可确保不会拉到需要
    # 现场编译的源码包（内网没有编译环境）
    "$PYBIN" -m pip download -r "$req" -d "$dest" \
        "${CONSTRAINT_ARGS[@]}" \
        --only-binary=:all: \
        --python-version "$TARGET_PY" --implementation cp --abi "cp${TARGET_PY}" \
        "${PLATFORM_TAGS[@]}" 2>&1 | tail -15
    local rc=${PIPESTATUS[0]}
    if [[ $rc -ne 0 ]]; then
        echo "   ✗ 下载失败（rc=$rc）"
        echo "     常见原因：某个包在允许的版本范围内都没有 manylinux2014 wheel。"
        echo "     处理办法：看上面报错里是哪个包，在"
        echo "               $CONSTRAINTS"
        echo "               中给它加一条上界（例如 somepkg<X.Y），再重跑本脚本。"
        echo "     已知的坑（该文件中已预置约束）：greenlet<3.2、pandas<2.3。"
        return 1
    fi
    echo "   ✓ 完成，当前共 $(find "$dest" -maxdepth 1 -name '*.whl' | wc -l) 个 wheel"
    return 0
}

FAIL=0

# ---- 平台自身依赖 ----
if [[ "$DO_PLATFORM" == "1" ]]; then
    download "$BACKEND_DIR/requirements.txt" "$BACKEND_DIR/wheels" "平台依赖 (wheels/)" || FAIL=1
fi

# ---- 各微应用（插件）依赖 ----
if [[ "$DO_APPS" == "1" && -d "$BACKEND_DIR/apps" ]]; then
    for appdir in "$BACKEND_DIR"/apps/*/; do
        [[ -d "$appdir" ]] || continue
        app="$(basename "$appdir")"
        download "$appdir/requirements.txt" "$appdir/packages" "微应用插件: $app" || FAIL=1
    done
fi

# ---- 复检 ----
echo
echo "=================================================================="
echo " 运行兼容性复检"
echo "=================================================================="
"$PYBIN" "$SCRIPT_DIR/check_offline_deps.py" || FAIL=1

if [[ "$FAIL" != "0" ]]; then
    echo
    echo "存在问题，请按上方提示修正后重跑。"
    exit 1
fi
echo
echo "全部依赖已就绪，可以打包发往内网。"
