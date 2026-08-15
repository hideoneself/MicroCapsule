"""
MicroCapsule dist package builder

Usage: python build_dist.py (from backend/ directory)
Output: ../platform_dist.tar.gz
"""
import os
import sys
import tarfile
from pathlib import Path


def get_backend_dir() -> Path:
    return Path(__file__).parent.resolve()


def get_project_dir() -> Path:
    return get_backend_dir().parent


def build_tarball():
    backend_dir = get_backend_dir()
    project_dir = get_project_dir()
    output_file = project_dir / "platform_dist.tar.gz"

    exclude_top = {
        "data", "logs", "uploads",
        "__pycache__", ".pytest_cache", "dist", "build", "tests", ".git",
        # config.ini 是机器本地文件（含首次启动生成的 secret_key），不得随包分发
        "config.ini",
        # Docker 部署文件已从项目移除，不再随部署包分发
        "Dockerfile", "docker-compose.yml", ".dockerignore",
    }
    exclude_dirs = {
        "venv", "__pycache__", ".pytest_cache", ".git",
        "env", ".venv", "node_modules",
    }
    # 可选：Ubuntu 目标机可设置 DIST_SKIP_CENTOS=1 跳过 CentOS 专用产物，
    # 显著减小 platform_dist.tar.gz 体积（centos-rpms/python310_prebuilt.tar.gz 体积较大）
    if os.environ.get("DIST_SKIP_CENTOS") == "1":
        exclude_top.update({"centos-rpms", "python-src", "python310_prebuilt.tar.gz"})
    exclude_file_suffixes = (".pyc", ".pyo", ".log")
    exclude_file_names = {
        "platform.db", "platform.db-wal", "platform.db-shm",
        ".DS_Store", "Thumbs.db",
    }

    key_dirs = ["wheels", "python-src", "centos-rpms"]

    def is_excluded_file(name: str) -> bool:
        if name in exclude_file_names:
            return True
        return any(name.endswith(suf) for suf in exclude_file_suffixes)

    for kd in key_dirs:
        kd_path = backend_dir / kd
        if kd_path.is_dir() and any(kd_path.iterdir()):
            print(f"[INFO]  found {kd}/")
        else:
            print(f"[WARN]  {kd}/ empty or missing")

    print(f"[INFO]  packaging backend/ -> {output_file} ...")
    file_count = 0

    with tarfile.open(output_file, "w:gz") as tar:
        for item in backend_dir.iterdir():
            name = item.name
            if name in exclude_top:
                continue
            if item.is_dir():
                for root, dirs, files in os.walk(item):
                    dirs[:] = [d for d in dirs if d not in exclude_dirs]
                    for f in files:
                        if is_excluded_file(f):
                            continue
                        full_path = Path(root) / f
                        rel = full_path.relative_to(backend_dir)
                        tar.add(full_path, arcname="backend/" + rel.as_posix())
                        file_count += 1
            else:
                if is_excluded_file(name):
                    continue
                tar.add(item, arcname="backend/" + name)
                file_count += 1

    size_mb = output_file.stat().st_size / (1024 * 1024)
    print(f"[INFO]  done: {output_file} ({size_mb:.1f} MB)")
    return file_count


def main():
    print("=" * 56)
    print("  MicroCapsule Dist Package Builder")
    print("=" * 56)
    file_count = build_tarball()
    print(f"[INFO]  {file_count} files packaged")
    print()
    print("Next: copy platform_dist.tar.gz + install.sh to target server")
    print("      then run: sudo bash install.sh")
    print("=" * 56)


if __name__ == "__main__":
    main()
