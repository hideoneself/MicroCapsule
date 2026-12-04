"""
MicroCapsule dist package builder

Usage: python build_dist.py (from backend/ directory)
Output: ../platform_dist.tar.gz
"""
import os
import sys
import tarfile
import argparse
import gzip
import hashlib
import json
import io
import ast
import re
from datetime import datetime, timezone
from pathlib import Path

from app.services.release_signing import KEY_ID_RE, canonical_manifest_bytes, load_private_key_file_and_identity, sign_manifest


def get_backend_dir() -> Path:
    return Path(__file__).parent.resolve()


def get_project_dir() -> Path:
    return get_backend_dir().parent


def _source_date_epoch(*, required: bool) -> int:
    value = os.environ.get("SOURCE_DATE_EPOCH")
    if value is None:
        if required:
            raise SystemExit("SOURCE_DATE_EPOCH is required for reproducible release archives")
        return 0
    try:
        epoch = int(value)
    except ValueError as exc:
        raise SystemExit("SOURCE_DATE_EPOCH must be a non-negative integer") from exc
    if epoch < 0:
        raise SystemExit("SOURCE_DATE_EPOCH must be a non-negative integer")
    try:
        datetime.fromtimestamp(epoch, timezone.utc)
    except (OverflowError, OSError, ValueError) as exc:
        raise SystemExit("SOURCE_DATE_EPOCH is outside the supported date range") from exc
    return epoch


def _release_field(name: str, value: str) -> str:
    if not isinstance(value, str) or not value or len(value) > 64:
        raise SystemExit(f"--{name} must contain 1 to 64 characters")
    return value


def _normalized_tarinfo(info: tarfile.TarInfo, epoch: int) -> tarfile.TarInfo:
    info.uid = 0
    info.gid = 0
    info.uname = ""
    info.gname = ""
    info.mtime = epoch
    info.mode = 0o755 if info.mode & 0o111 else 0o644
    return info


def _asset_version(backend_dir: Path) -> str:
    digest = hashlib.sha256()
    for relative in ("static/js/app.js", "static/css/style.css"):
        try:
            digest.update((backend_dir / relative).read_bytes())
        except OSError:
            continue
    return digest.hexdigest()


def _migration_head(backend_dir: Path) -> str:
    revisions = set()
    parents = set()
    for path in sorted((backend_dir / "alembic" / "versions").glob("*.py")):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        except (OSError, SyntaxError) as exc:
            raise SystemExit(f"Cannot determine migration head from {path.name}") from exc
        values = {}
        for node in tree.body:
            if isinstance(node, (ast.Assign, ast.AnnAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                for target in targets:
                    if isinstance(target, ast.Name) and target.id in {"revision", "down_revision"}:
                        try:
                            values[target.id] = ast.literal_eval(node.value)
                        except (ValueError, TypeError):
                            pass
        revision = values.get("revision")
        down = values.get("down_revision")
        if isinstance(revision, str):
            revisions.add(revision)
        if isinstance(down, str):
            parents.add(down)
        elif isinstance(down, (tuple, list)):
            parents.update(value for value in down if isinstance(value, str))
    heads = sorted(revisions - parents)
    if not revisions:
        return "none"
    if len(heads) != 1:
        raise SystemExit("Release build requires exactly one Alembic migration head")
    return heads[0]


def build_tarball(*, code_only=False, output=None, version=None, commit=None, key_id=None, signing_key=None):
    backend_dir = get_backend_dir()
    project_dir = get_project_dir()
    explicit_release = version is not None or commit is not None
    if explicit_release and (version is None or commit is None):
        raise SystemExit("--version and --commit must be supplied together")
    if not explicit_release:
        version, commit = "development", "unknown"
    version = _release_field("version", version)
    commit = _release_field("commit", commit)
    if not isinstance(key_id, str) or KEY_ID_RE.fullmatch(key_id) is None or signing_key is None:
        raise SystemExit("--key-id and --signing-key are required for signed release builds")
    signing_key = Path(signing_key).absolute()
    try:
        private_key, signing_key_identity = load_private_key_file_and_identity(signing_key)
    except (OSError, ValueError) as exc:
        raise SystemExit(f"Cannot use signing key: {exc}") from exc
    resolved_signing_key = signing_key.resolve(strict=True)
    try:
        resolved_signing_key.relative_to(backend_dir)
    except ValueError:
        pass
    else:
        raise SystemExit("Signing key must be stored outside the release source tree")
    epoch = _source_date_epoch(required=explicit_release)
    output_file = Path(output) if output else project_dir / (
        "platform_code_ubuntu2404.tar.gz" if code_only else "platform_dist.tar.gz"
    )
    if not code_only:
        target_file = backend_dir / "wheels" / "target.json"
        if not target_file.exists():
            raise SystemExit("Prepare Ubuntu 24.04 wheels first, or use --code-only (not an offline deployment bundle).")
        target = json.loads(target_file.read_text())
        if target.get("ubuntu") != "24.04" or target.get("python") != "3.12":
            raise SystemExit("Wheel target does not match Ubuntu 24.04 / Python 3.12")

    exclude_top = {
        "data", "logs", "uploads", "apps",
        "__pycache__", ".pytest_cache", "dist", "build", "tests", ".git",
        # config.ini 是机器本地文件（含首次启动生成的 secret_key），不得随包分发
        "config.ini", "release.json", "release.sig", "backups", "trust", "release-trust", "etc",
        # Docker 部署文件已从项目移除，不再随部署包分发
        "Dockerfile", "docker-compose.yml", ".dockerignore",
        "centos-rpms", "python-src", "python310_prebuilt.tar.gz", "runtime-debs",
    }
    if code_only:
        exclude_top.add("wheels")
    exclude_dirs = {
        "venv", "__pycache__", ".pytest_cache", ".git",
        "env", ".venv", "node_modules",
    }
    exclude_file_suffixes = (".pyc", ".pyo", ".log")
    exclude_file_names = {
        "platform.db", "platform.db-wal", "platform.db-shm",
        ".DS_Store", "Thumbs.db",
    }

    key_dirs = [] if code_only else ["wheels"]

    def is_excluded_file(name: str) -> bool:
        if name.startswith(".") or name in exclude_file_names:
            return True
        return any(name.endswith(suf) for suf in exclude_file_suffixes)

    for kd in key_dirs:
        kd_path = backend_dir / kd
        if kd_path.is_dir() and any(kd_path.iterdir()):
            print(f"[INFO]  found {kd}/")
        else:
            print(f"[WARN]  {kd}/ empty or missing")

    print(f"[INFO]  packaging backend/ -> {output_file} ...")
    package_files = []
    for item in sorted(backend_dir.iterdir(), key=lambda path: path.name):
        name = item.name
        if name.startswith(".") or name in exclude_top or name.startswith(("wheels.backup.", ".wheels-build.")):
            continue
        if item.is_dir():
            for root, dirs, files in os.walk(item):
                dirs[:] = sorted(d for d in dirs if d not in exclude_dirs and not d.startswith("."))
                for f in sorted(files):
                    if is_excluded_file(f):
                        continue
                    full_path = Path(root) / f
                    relative = full_path.relative_to(backend_dir)
                    if relative.parts[:2] == ("deploy", "systemd") or relative.suffix in {
                        ".service", ".path", ".socket", ".timer",
                    }:
                        continue
                    package_files.append((relative, full_path))
        else:
            if is_excluded_file(name) or item.suffix in {".service", ".path", ".socket", ".timer"}:
                continue
            package_files.append((item.relative_to(backend_dir), item))

    package_files.sort(key=lambda pair: pair[0].as_posix())
    for _relative, path in package_files:
        try:
            info = path.stat()
        except OSError as exc:
            raise SystemExit(f"Cannot inspect release input: {path}") from exc
        if (info.st_dev, info.st_ino) == signing_key_identity:
            raise SystemExit("Signing key inode must not appear in release inputs")
    inventory = {
        relative.as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for relative, path in package_files
    }
    manifest_data = {
            "format": 2,
            "version": version,
            "commit": commit,
            "asset_version": _asset_version(backend_dir),
            "built_at": datetime.fromtimestamp(epoch, timezone.utc).isoformat().replace("+00:00", "Z"),
            "ubuntu": "24.04",
            "python": "3.12",
            "migration_head": _migration_head(backend_dir),
            "key_id": key_id,
            "files": inventory,
        }
    manifest = canonical_manifest_bytes(manifest_data)
    signature = sign_manifest(manifest_data, private_key).encode("ascii")

    with output_file.open("wb") as raw_archive:
        with gzip.GzipFile(fileobj=raw_archive, mode="wb", filename="", mtime=epoch) as compressed:
            with tarfile.open(fileobj=compressed, mode="w") as tar:
                for relative, path in package_files:
                    tar.add(
                        path,
                        arcname="backend/" + relative.as_posix(),
                        recursive=False,
                        filter=lambda info: _normalized_tarinfo(info, epoch),
                    )
                info = tarfile.TarInfo("backend/release.json")
                info.size = len(manifest)
                info.mode = 0o644
                tar.addfile(_normalized_tarinfo(info, epoch), io.BytesIO(manifest))
                signature_info = tarfile.TarInfo("backend/release.sig")
                signature_info.size = len(signature)
                signature_info.mode = 0o644
                tar.addfile(_normalized_tarinfo(signature_info, epoch), io.BytesIO(signature))
    file_count = len(package_files) + 2

    size_mb = output_file.stat().st_size / (1024 * 1024)
    digest = hashlib.sha256(output_file.read_bytes()).hexdigest()
    output_file.with_suffix(output_file.suffix + ".sha256").write_text(
        f"{digest}  {output_file.name}\n"
    )
    print(f"[INFO]  done: {output_file} ({size_mb:.1f} MB)")
    return file_count


def build_offline_docker_release(argv):
    """Docker packaging is independent of the native systemd wheel bundle."""
    import runpy
    release = runpy.run_path(str(get_backend_dir() / 'docker' / 'offline_release.py'))
    return release['main'](['build', *argv])


def main():
    if '--docker-offline' in sys.argv[1:]:
        arguments = list(sys.argv[1:])
        arguments.remove('--docker-offline')
        raise SystemExit(build_offline_docker_release(arguments))
    print("=" * 56)
    print("  MicroCapsule Dist Package Builder")
    print("=" * 56)
    parser = argparse.ArgumentParser()
    parser.add_argument("--code-only", action="store_true", help="Exclude offline wheels; not ready for offline deployment")
    parser.add_argument("--output", help="Output archive path")
    parser.add_argument("--version", help="Platform release version (must be used with --commit)")
    parser.add_argument("--commit", help="Source commit identifier (must be used with --version)")
    parser.add_argument("--key-id", required=True, help="Trusted release signing key identifier")
    parser.add_argument("--signing-key", required=True, help="Offline raw Ed25519 private key (mode 0600)")
    args = parser.parse_args()
    file_count = build_tarball(
        code_only=args.code_only,
        output=args.output,
        version=args.version,
        commit=args.commit,
        key_id=args.key_id,
        signing_key=args.signing_key,
    )
    print(f"[INFO]  {file_count} files packaged")
    print()
    if args.code_only:
        print("Code package only. Prepare wheels and OS dependencies before offline deployment.")
    else:
        print("Next: copy the signed archive and trusted installer with adjacent deploy/systemd units; supply the public key separately")
        print("      then run: sudo bash install.sh")
    print("=" * 56)


if __name__ == "__main__":
    main()
