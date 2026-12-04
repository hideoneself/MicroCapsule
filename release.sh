#!/bin/bash
#
# 微舱（MicroCapsule）— 构建离线部署包并发布到【本仓库】的 GitHub Release
#
# 用法（在仓库根目录执行）:
#   ./release.sh 1.2.0                 # 构建并发布
#   ./release.sh 1.2.0 --no-build      # 跳过构建，只上传已有产物
#   ./release.sh 1.2.0 --draft         # 先创建草稿，人工确认后再发布
#
# 前置（一次性）:
#   brew install gh        # 安装 GitHub CLI
#   gh auth login          # 用 GitHub 账号授权
#
# 产物说明: build_dist.py 会把 platform_dist.tar.gz 输出到仓库上一级目录
# （与 install.sh 同级），本脚本会自动定位并上传到本仓库的 Release。
#
set -euo pipefail

VERSION="${1:?用法: ./release.sh <version> [--no-build|--draft]}"
TAG="v${VERSION#v}"   # 去掉用户可能多带的 v 前缀，统一生成 vX.Y.Z

NO_BUILD=0
DRAFT=""
for arg in "${@:2}"; do
    case "$arg" in
        --no-build) NO_BUILD=1 ;;
        --draft)    DRAFT="--draft" ;;
        *) echo "[ERROR] 未知参数: $arg" >&2; exit 2 ;;
    esac
done

REPO_ROOT="$(cd "$(dirname "$0")" && pwd)"

require_gh() {
    if ! command -v gh >/dev/null 2>&1; then
        echo "[ERROR] 未找到 gh（GitHub CLI）。请先执行:" >&2
        echo "         brew install gh && gh auth login" >&2
        exit 1
    fi
}

detect_repo() {
    local url
    url="$(git -C "$REPO_ROOT" remote get-url origin 2>/dev/null || true)"
    REPO="$(echo "$url" | sed -E 's#(https://github.com/|git@github.com:)##; s#\.git$##')"
    if [ -z "$REPO" ] || [ "$REPO" = "$url" ]; then
        echo "[ERROR] 无法从 git remote 解析仓库名（当前 remote: ${url:-无}）" >&2
        echo "        请先设置: git remote add origin https://github.com/<owner>/<repo>.git" >&2
        exit 1
    fi
}

build() {
    if [ "$NO_BUILD" = "1" ]; then
        echo "[INFO] 跳过构建（--no-build），使用已有产物"
        return
    fi
    echo "[INFO] 构建部署包 ..."
    local commit source_epoch
    : "${MICROCAPSULE_RELEASE_KEY_ID:?请设置 MICROCAPSULE_RELEASE_KEY_ID}"
    : "${MICROCAPSULE_RELEASE_PRIVATE_KEY:?请设置 MICROCAPSULE_RELEASE_PRIVATE_KEY}"
    commit="$(git -C "$REPO_ROOT" rev-parse HEAD)"
    source_epoch="$(git -C "$REPO_ROOT" show -s --format=%ct "$commit")"
    (cd "$REPO_ROOT" && SOURCE_DATE_EPOCH="$source_epoch" python3 build_dist.py \
        --version "${VERSION#v}" --commit "$commit" \
        --key-id "$MICROCAPSULE_RELEASE_KEY_ID" \
        --signing-key "$MICROCAPSULE_RELEASE_PRIVATE_KEY")
}

dist_path() {
    echo "$(cd "$REPO_ROOT/.." && pwd)/platform_dist.tar.gz"
}

publish() {
    local dist="$1"
    local checksum="${dist}.sha256"
    if [ ! -f "$dist" ]; then
        echo "[ERROR] 未找到部署包: $dist" >&2
        echo "        请先构建: cd \"$REPO_ROOT\" && python3 build_dist.py" >&2
        exit 1
    fi
    if [ ! -f "$checksum" ]; then
        echo "[ERROR] 未找到校验文件: $checksum" >&2
        exit 1
    fi
    echo "[INFO] 发布到 $REPO (tag=$TAG, 产物=$dist, 校验=$checksum) ..."
    # shellcheck disable=SC2086
    gh release create "$TAG" "$dist" "$checksum" \
        --repo "$REPO" \
        --title "$TAG" \
        --notes "微舱（MicroCapsule）离线部署包 $TAG

生成时间: $(date '+%Y-%m-%d %H:%M:%S')
产物: platform_dist.tar.gz、platform_dist.tar.gz.sha256
" \
        $DRAFT
}

require_gh
detect_repo
build

DIST="$(dist_path)"
publish "$DIST"

echo ""
echo "✅ 发布完成: https://github.com/$REPO/releases/tag/$TAG"
