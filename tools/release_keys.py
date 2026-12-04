#!/usr/bin/env python3
"""Offline Ed25519 release-key generation and signing utility."""

from __future__ import annotations

import argparse
import base64
import json
import os
import stat
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat, PublicFormat

from app.services.release_signing import canonical_manifest_bytes, load_private_key_file, sign_manifest


def _atomic_create(path: Path, data: bytes, mode: int) -> None:
    path = path.absolute()
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() or path.is_symlink():
        raise RuntimeError(f"refusing to overwrite {path}")
    fd, temporary = tempfile.mkstemp(prefix=".release-key-", dir=path.parent)
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "wb", closefd=True) as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        fd = -1
        os.link(temporary, path, follow_symlinks=False)
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if fd >= 0:
            os.close(fd)
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
    if path.lstat().st_nlink != 1:
        path.unlink(missing_ok=True)
        raise RuntimeError("created key file has an unexpected link count")


def _public_bytes(private: bytes) -> bytes:
    return Ed25519PrivateKey.from_private_bytes(private).public_key().public_bytes(
        Encoding.Raw, PublicFormat.Raw
    )


def generate(private_path: Path, public_path: Path) -> None:
    private = Ed25519PrivateKey.generate().private_bytes(
        Encoding.Raw, PrivateFormat.Raw, NoEncryption()
    )
    _atomic_create(private_path, private, 0o600)
    try:
        _atomic_create(public_path, base64.b64encode(_public_bytes(private)) + b"\n", 0o644)
    except Exception:
        private_path.unlink(missing_ok=True)
        raise


def export_public(private_path: Path, public_path: Path) -> None:
    private = load_private_key_file(private_path)
    _atomic_create(public_path, base64.b64encode(_public_bytes(private)) + b"\n", 0o644)


def sign_file(private_path: Path, manifest_path: Path, signature_path: Path) -> None:
    private = load_private_key_file(private_path)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    canonical_manifest_bytes(manifest)
    signature = sign_manifest(manifest, private).encode("ascii")
    _atomic_create(signature_path, signature, 0o644)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Offline MicroCapsule release key utility")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("generate", "public"):
        command = commands.add_parser(name)
        command.add_argument("--private", required=True, type=Path)
        command.add_argument("--public", required=True, type=Path)
    sign = commands.add_parser("sign")
    sign.add_argument("--private", required=True, type=Path)
    sign.add_argument("--manifest", required=True, type=Path)
    sign.add_argument("--signature", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "generate":
            generate(args.private, args.public)
        elif args.command == "public":
            export_public(args.private, args.public)
        else:
            sign_file(args.private, args.manifest, args.signature)
    except (OSError, RuntimeError, ValueError, json.JSONDecodeError) as exc:
        print(f"release key operation failed: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
