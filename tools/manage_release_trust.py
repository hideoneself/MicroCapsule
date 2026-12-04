#!/usr/bin/env python3
"""Local root-only management of trusted Ed25519 release public keys."""

import argparse
import base64
import os
import stat
import sys
import tempfile
import fcntl
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.services.release_signing import KEY_ID_RE
from app.services.release_trust import DEFAULT_TRUST_DIR, TrustStore


def _require_root() -> None:
    if os.geteuid() != 0:
        raise SystemExit("release trust management requires root")


def _safe_root(root: Path, *, expected_uid: int = 0) -> Path:
    root = Path(root)
    info = root.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != expected_uid or stat.S_IMODE(info.st_mode) & 0o022:
        raise SystemExit("unsafe release trust directory")
    return root


@contextmanager
def _locked_root(root: Path, *, expected_uid: int = 0):
    root = _safe_root(root, expected_uid=expected_uid)
    before = root.lstat()
    fd = os.open(root, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0))
    try:
        opened = os.fstat(fd)
        if ((opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino)
                or opened.st_uid != expected_uid or not stat.S_ISDIR(opened.st_mode)
                or stat.S_IMODE(opened.st_mode) & 0o022):
            raise SystemExit("unsafe release trust directory")
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield root, fd
    finally:
        try: fcntl.flock(fd, fcntl.LOCK_UN)
        finally: os.close(fd)


def _read_public(path: Path) -> str:
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise SystemExit("public key must be a regular file")
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    try:
        opened = os.fstat(fd)
        if (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino):
            raise SystemExit("public key changed while opening")
        raw = os.read(fd, 257)
        if os.read(fd, 1):
            raise SystemExit("invalid Ed25519 public key")
    finally:
        os.close(fd)
    if len(raw) == 32:
        return base64.b64encode(raw).decode("ascii")
    try:
        text = raw.decode("ascii").strip()
        decoded = base64.b64decode(text, validate=True)
    except Exception as exc:
        raise SystemExit("invalid Ed25519 public key") from exc
    if len(decoded) != 32 or base64.b64encode(decoded).decode("ascii") != text:
        raise SystemExit("invalid Ed25519 public key")
    return text


def add(root: Path, key_id: str, source: Path, *, expected_uid: int = 0) -> None:
    if KEY_ID_RE.fullmatch(key_id) is None:
        raise SystemExit("invalid key id")
    value = _read_public(source) + "\n"
    with _locked_root(root, expected_uid=expected_uid) as (root, directory_fd):
        destination = root / (key_id + ".pub")
        if destination.exists() or destination.is_symlink():
            store = TrustStore.load(root, expected_uid=expected_uid)
            if key_id in store.keys and destination.read_text("ascii") == value:
                return
            raise SystemExit("trusted key already exists")
        fd, temporary = tempfile.mkstemp(prefix=".trust-", dir=root)
        installed = False
        try:
            os.fchmod(fd, 0o644)
            with os.fdopen(fd, "w", encoding="ascii") as handle:
                handle.write(value); handle.flush(); os.fsync(handle.fileno())
            os.link(temporary, destination, follow_symlinks=False)
            installed = True
            os.unlink(temporary)
            os.fsync(directory_fd)
            TrustStore.load(root, expected_uid=expected_uid)
        except Exception:
            if installed:
                destination.unlink(missing_ok=True)
                try: os.fsync(directory_fd)
                except OSError: pass
            raise
        finally:
            Path(temporary).unlink(missing_ok=True)


def remove(root: Path, key_id: str, *, expected_uid: int = 0) -> None:
    if KEY_ID_RE.fullmatch(key_id) is None:
        raise SystemExit("invalid key id")
    with _locked_root(root, expected_uid=expected_uid) as (root, directory_fd):
        store = TrustStore.load(root, expected_uid=expected_uid)
        if key_id not in store.keys:
            raise SystemExit("trusted key does not exist")
        if len(store.keys) <= 1:
            raise SystemExit("refusing to remove the last trusted release key")
        target = root / (key_id + ".pub")
        info = target.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != expected_uid or info.st_nlink != 1:
            raise SystemExit("unsafe trusted key")
        saved = target.read_bytes(); mode = stat.S_IMODE(info.st_mode)
        target.unlink()
        try:
            os.fsync(directory_fd)
        except Exception:
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
            try:
                os.write(fd, saved); os.fsync(fd)
            finally:
                os.close(fd)
            try: os.fsync(directory_fd)
            except OSError: pass
            raise


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--trust-dir", type=Path, default=DEFAULT_TRUST_DIR)
    sub = parser.add_subparsers(dest="command", required=True)
    add_parser = sub.add_parser("add"); add_parser.add_argument("key_id"); add_parser.add_argument("public_key", type=Path)
    remove_parser = sub.add_parser("remove"); remove_parser.add_argument("key_id")
    sub.add_parser("list")
    args = parser.parse_args(argv)
    _require_root()
    if args.command == "add": add(args.trust_dir, args.key_id, args.public_key)
    elif args.command == "remove": remove(args.trust_dir, args.key_id)
    else:
        with _locked_root(args.trust_dir) as (root, _fd):
            store = TrustStore.load(root)
            for key_id in sorted(store.keys): print(key_id)
    return 0


if __name__ == "__main__":
    sys.exit(main())
