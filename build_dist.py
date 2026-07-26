"""
微舱（MicroCapsule）分发包构建脚本

用途：在可联网的开发机上执行，生成用于内网离线部署的 platform_dist.tar.gz。

流程：
    两步构建法：
    第 1 步：在 Ubuntu 22.04 服务器上运行 prepare_offline_env.sh，
            下载 Linux 兼容的依赖 wheel 到 backend/wheels/ 目录
    第 2 步：在开发机上运行本脚本，将 wheels/ 等必要文件打包到分发包中

用法：
    # 在 Ubuntu 开发机/服务器上（有网络）：
    chmod +x prepare_offline_env.sh && ./prepare_offline_env.sh

    # 然后在任意机器上：
    cd backend
    python build_dist.py

输出：
    ../platform_dist.tar.gz
"""
import os
import sys
import shutil
import subprocess
import tarfile
from pathlib import Path


def get_backend_dir() -> Path:
    return Path(__file__).parent.resolve()


def get_project_dir() -> Path:
    return get_backend_dir().parent


def download_wheels():
    """下载 requirements.txt 中的所有依赖到 wheels/ 目录"""
    backend_dir = get_backend_dir()
    req_file = backend_dir / "requirements.txt"
    wheels_dir = backend_dir / "wheels"

    if not req_file.exists():
        print(f"[ERROR] 未找到 requirements.txt: {req_file}")
        sys.exit(1)

    print(f"[INFO] 下载离线依赖到 {wheels_dir} ...")
    wheels_dir.mkdir(parents=True, exist_ok=True)

    cmd = [
        sys.executable, "-m", "pip", "download",
        "-r", str(req_file),
        "-d", str(wheels_dir),
        "--only-binary=:all:",
    ]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        # 部分包（如 bcrypt）可能没有预编译 wheel，尝试回退到源码下载
        print(f"[WARN] --only-binary 下载失败，回退到允许源码下载...")
        cmd = [
            sys.executable, "-m", "pip", "download",
            "-r", str(req_file),
            "-d", str(wheels_dir),
        ]
        result = subprocess.run(cmd, capture_output=True, text=True)
        if result.returncode != 0:
            print(f"[ERROR] 依赖下载失败：\n{result.stderr}")
            sys.exit(1)

    whl_count = len(list(wheels_dir.glob("*.whl"))) + len(list(wheels_dir.glob("*.tar.gz")))
    print(f"[INFO] 离线依赖下载完成，共 {whl_count} 个包")


def build_tarball():
    """将 backend 目录打包为 platform_dist.tar.gz"""
    backend_dir = get_backend_dir()
    project_dir = get_project_dir()
    output_file = project_dir / "platform_dist.tar.gz"

    # 完全排除的顶层目录/文件（运行时数据、临时产物）
    # 注意：apps/、wheels/、alembic/ 必须保留（apps 含样例微应用，wheels 含离线依赖）
    exclude_top = {
        "data", "logs", "uploads",  # wheels/ 保留以支持离线部署
        "__pycache__", ".pytest_cache", "dist", "build",
    }
    # 递归遍历时排除的目录名（任意层级）
    # 注意：offline/ 存放 CentOS7 自编译 Python 运行时包，体积大且需单独分发，不进平台包
    exclude_dirs = {
        "venv", "__pycache__", ".pytest_cache", ".git",
        "env", ".venv", "node_modules", "offline",
    }
    # 递归遍历时排除的文件后缀/名
    exclude_file_suffixes = (".pyc", ".pyo", ".log")
    exclude_file_names = {
        "platform.db", "platform.db-wal", "platform.db-shm",
        ".DS_Store", "Thumbs.db",
    }

    def is_excluded_file(name: str) -> bool:
        if name in exclude_file_names:
            return True
        return any(name.endswith(suf) for suf in exclude_file_suffixes)

    print(f"[INFO] 打包 backend/ 到 {output_file} ...")

    file_count = 0
    with tarfile.open(output_file, "w:gz") as tar:
        # 遍历 backend 目录，保留 apps/ wheels/ alembic/ 等必要内容
        # 所有文件统一放在 backend/ 前缀下，便于 install.sh 用 strip-components=1 解包
        for item in backend_dir.iterdir():
            name = item.name
            if name in exclude_top:
                continue
            if item.is_dir():
                # 递归添加目录，过滤 venv / __pycache__ / 日志等
                for root, dirs, files in os.walk(item):
                    dirs[:] = [d for d in dirs if d not in exclude_dirs]
                    for f in files:
                        if is_excluded_file(f):
                            continue
                        full_path = Path(root) / f
                        rel = full_path.relative_to(backend_dir)
                        tar.add(full_path, arcname=f"backend/{rel.as_posix()}")
                        file_count += 1
            else:
                if is_excluded_file(name):
                    continue
                tar.add(item, arcname=f"backend/{name}")
                file_count += 1

    size_mb = output_file.stat().st_size / (1024 * 1024)
    print(f"[INFO] 打包完成: {output_file} ({size_mb:.1f} MB)")
    return file_count


def main():
    """构建分发包主流程"""
    print("=" * 56)
    print("  微舱（MicroCapsule）分发包构建工具")
    print("=" * 56)

    # 步骤：打包 backend/ （wheels/ 需提前通过 prepare_offline_env.sh 准备好）
    file_count = build_tarball()

    print(f"[INFO] 共打包 {file_count} 个文件")
    print()
    print("[INFO] 构建完成！离线部署步骤：")
    print("  1. 将以下三个文件上传到内网 Ubuntu 22.04 服务器的同一目录：")
    print("     - platform_dist.tar.gz  (本工具生成的离线分发包)")
    print("     - install.sh            (部署脚本，需单独上传，不在包内)")
    print("     - prepare_offline_env.sh (仅首次构建时需要)")
    print("  2. 在内网服务器上执行: sudo bash install.sh")
    print("      (install.sh 会自动检测 wheels/ 目录并离线安装)")
    print("  3. 如需更新依赖：重新运行 prepare_offline_env.sh 后重新打包")
    print("  4. 如需卸载: sudo bash uninstall.sh  (保留数据)")
    print("                sudo bash uninstall.sh --purge  (彻底删除)")
    print("=" * 56)


if __name__ == "__main__":
    main()