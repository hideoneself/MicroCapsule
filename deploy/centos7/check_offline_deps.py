#!/usr/bin/env python3
"""
离线依赖 CentOS 7 兼容性预检工具
==================================================================
用途：在【构建机】上把离线包发往内网之前，先检查所有 .whl 是否真的能在
      CentOS 7（glibc 2.17 / x86_64 / CPython 3.10）上安装。

背景：CentOS 7 的 glibc 是 2.17。近年 PyPI 上很多包只发布
      manylinux_2_24 / 2_28 / 2_34 的 wheel，这些在 CentOS 7 上**装不上**。
      内网是离线环境，一旦漏带兼容 wheel，现场无法临时下载，只能重新跑一趟。
      所以务必在出库前跑一次本脚本。

检查范围（默认自动发现）：
    backend/wheels/                 平台自身依赖
    backend/apps/<app>/packages/    各微应用（插件）的离线依赖

用法：
    python3 deploy/centos7/check_offline_deps.py
    python3 deploy/centos7/check_offline_deps.py --dir /path/to/wheels
    python3 deploy/centos7/check_offline_deps.py --glibc 2.17 --python 310

退出码：0 = 全部兼容；1 = 存在不兼容且无替代版本（会阻断离线安装）
"""
import argparse
import os
import re
import sys
from collections import defaultdict

# 旧式 manylinux 别名 -> 对应最低 glibc
LEGACY_ALIASES = {
    "manylinux1": (2, 5),
    "manylinux2010": (2, 12),
    "manylinux2014": (2, 17),
}


def parse_args():
    p = argparse.ArgumentParser(description="CentOS 7 离线依赖兼容性预检")
    p.add_argument("--dir", action="append", default=None,
                   help="要检查的目录（可多次指定）；默认自动发现 wheels/ 与 apps/*/packages/")
    p.add_argument("--glibc", default="2.17", help="目标 glibc 版本，默认 2.17（CentOS 7）")
    p.add_argument("--python", default="310", help="目标 CPython 版本，默认 310")
    p.add_argument("--arch", default="x86_64", help="目标架构，默认 x86_64")
    return p.parse_args()


def backend_dir() -> str:
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def discover_dirs() -> list:
    base = backend_dir()
    found = []
    w = os.path.join(base, "wheels")
    if os.path.isdir(w):
        found.append(w)
    apps = os.path.join(base, "apps")
    if os.path.isdir(apps):
        for name in sorted(os.listdir(apps)):
            pk = os.path.join(apps, name, "packages")
            if os.path.isdir(pk):
                found.append(pk)
    return found


def platform_ok(plat: str, target_glibc, arch: str):
    """返回 (是否兼容, 说明)。"""
    if plat == "any":
        return True, "纯 Python"
    if plat == f"linux_{arch}":
        return True, "通用 linux 标签"
    m = re.match(r"^(manylinux1|manylinux2010|manylinux2014)_(\w+)$", plat)
    if m:
        if m.group(2) != arch:
            return False, f"架构 {m.group(2)}"
        v = LEGACY_ALIASES[m.group(1)]
        return v <= target_glibc, "glibc %d.%d" % v
    m = re.match(r"^manylinux_(\d+)_(\d+)_(\w+)$", plat)
    if m:
        if m.group(3) != arch:
            return False, f"架构 {m.group(3)}"
        v = (int(m.group(1)), int(m.group(2)))
        return v <= target_glibc, "glibc %d.%d" % v
    if plat.startswith("musllinux"):
        return False, "musl（非 glibc）"
    if "win" in plat or "macosx" in plat:
        return False, "非 Linux 平台"
    return False, f"未知标签 {plat}"


def interpreter_ok(py_tag: str, abi_tag: str, target_py: str) -> bool:
    """检查解释器/ABI 标签是否适用于目标 CPython。"""
    for t in py_tag.split("."):
        if t.startswith("py"):          # py3 / py2.py3 —— 纯 Python
            return True
        if t == f"cp{target_py}":
            return True
        if abi_tag == "abi3":           # 稳定 ABI：cp3X <= 目标版本即可
            m = re.match(r"^cp3(\d+)$", t)
            if m and int(m.group(1)) <= int(target_py[1:]):
                return True
    return False


def main():
    args = parse_args()
    gmaj, gmin = args.glibc.split(".")
    target_glibc = (int(gmaj), int(gmin))
    dirs = args.dir or discover_dirs()

    if not dirs:
        print("未发现任何依赖目录（wheels/ 或 apps/*/packages/）")
        return 0

    print("=" * 66)
    print(f" 离线依赖兼容性预检  目标: CentOS 7  glibc {args.glibc}  "
          f"CPython {args.python}  {args.arch}")
    print("=" * 66)

    blocking_total = 0

    for d in dirs:
        rel = os.path.relpath(d, backend_dir())
        wheels = sorted(f for f in os.listdir(d) if f.endswith(".whl"))
        sdists = sorted(f for f in os.listdir(d)
                        if f.endswith((".tar.gz", ".zip")) and not f.endswith(".whl"))

        # 按包名归组，判断"是否存在任一兼容版本"
        by_pkg = defaultdict(lambda: {"ok": [], "bad": []})
        for f in wheels:
            stem = f[:-4]
            parts = stem.split("-")
            if len(parts) < 5:
                by_pkg[parts[0].lower()]["bad"].append((f, "文件名不规范"))
                continue
            name, py_tag, abi_tag, plat_tag = parts[0], parts[-3], parts[-2], parts[-1]
            key = name.lower().replace("_", "-")
            if not interpreter_ok(py_tag, abi_tag, args.python):
                by_pkg[key]["bad"].append((f, f"解释器不匹配（{py_tag}-{abi_tag}）"))
                continue
            reasons = []
            hit = None
            for plat in plat_tag.split("."):
                ok, why = platform_ok(plat, target_glibc, args.arch)
                if ok:
                    hit = why
                    break
                reasons.append(f"{plat}({why})")
            if hit:
                by_pkg[key]["ok"].append((f, hit))
            else:
                by_pkg[key]["bad"].append((f, "无兼容标签: " + ", ".join(reasons)))

        n_ok = sum(1 for k, v in by_pkg.items() if v["ok"])
        blocking = {k: v for k, v in by_pkg.items() if not v["ok"] and v["bad"]}
        redundant = {k: v for k, v in by_pkg.items() if v["ok"] and v["bad"]}

        print(f"\n── {rel}  （{len(wheels)} 个 wheel"
              + (f"，{len(sdists)} 个源码包" if sdists else "") + "）")

        # 空目录不能算"通过"：内网离线环境下没有 wheel 就等于装不上
        if not wheels:
            req_hint = os.path.join(os.path.dirname(d), "requirements.txt")
            if os.path.isfile(req_hint):
                print("   ✗ 目录为空，但同级存在 requirements.txt —— 离线安装必定失败")
                print(f"      修复: 运行 fetch_offline_deps.sh 为其备料")
                blocking_total += 1
            else:
                print("   ○ 目录为空（同级无 requirements.txt，视为无需依赖）")
            continue

        print(f"   ✓ 可安装的包: {n_ok}")

        if redundant:
            print(f"   ○ 冗余文件（同包已有兼容版本，可删以减小体积）: {len(redundant)}")
            for k, v in sorted(redundant.items()):
                for f, why in v["bad"]:
                    print(f"       - {f}")

        if blocking:
            print(f"   ✗ 阻断项（无任何兼容版本，离线安装会失败）: {len(blocking)}")
            for k, v in sorted(blocking.items()):
                for f, why in v["bad"]:
                    print(f"       ✗ {f}")
                    print(f"         原因: {why}")
                print(f"         修复: 用下方 fetch_offline_deps.sh 重新拉取 "
                      f"{k} 的 manylinux2014 版本（或降级到有该版本的发行版）")
            blocking_total += len(blocking)

        if sdists:
            print(f"   ! 含源码包（离线环境需要编译器，建议改用 wheel）: "
                  + ", ".join(sdists))

    print("\n" + "=" * 66)
    if blocking_total:
        print(f" 结论：发现 {blocking_total} 个阻断项，**不可直接用于 CentOS 7 离线部署**")
        print(" 请在联网机器上执行 deploy/centos7/fetch_offline_deps.sh 重新拉取后再打包。")
        print("=" * 66)
        return 1
    print(" 结论：全部依赖均可在 CentOS 7 离线安装 ✓")
    print("=" * 66)
    return 0


if __name__ == "__main__":
    sys.exit(main())
