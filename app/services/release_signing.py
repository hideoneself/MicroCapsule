"""Canonical Ed25519 signing primitives for offline release manifests."""

from __future__ import annotations

import base64
import binascii
import json
import re
import os
import stat
import math
from pathlib import Path
from collections.abc import Mapping

KEY_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")


class SignatureVerificationError(ValueError):
    """A release signature cannot be safely verified."""


def canonical_manifest_bytes(manifest: dict) -> bytes:
    if not isinstance(manifest, dict):
        raise TypeError("release manifest must be an object")
    seen = set()

    def validate(value, depth=0):
        if depth > 64:
            raise ValueError("release manifest is too deeply nested")
        if value is None or isinstance(value, (bool, int, str)):
            return
        if isinstance(value, float):
            if not math.isfinite(value):
                raise ValueError("release manifest contains a non-finite number")
            return
        if isinstance(value, (dict, list)):
            identity = id(value)
            if identity in seen:
                raise ValueError("release manifest contains a cycle")
            seen.add(identity)
            try:
                if isinstance(value, dict):
                    if any(not isinstance(key, str) for key in value):
                        raise ValueError("release manifest object keys must be strings")
                    for item in value.values():
                        validate(item, depth + 1)
                else:
                    for item in value:
                        validate(item, depth + 1)
            finally:
                seen.remove(identity)
            return
        raise ValueError("release manifest contains a non-JSON value")

    validate(manifest)
    try:
        return json.dumps(
            manifest,
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    except (TypeError, ValueError, UnicodeError) as exc:
        raise ValueError("release manifest cannot be canonically encoded") from exc


def _strict_signature(value: object) -> bytes:
    if not isinstance(value, str) or not value:
        raise SignatureVerificationError("release signature is invalid")
    try:
        raw = base64.b64decode(value, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise SignatureVerificationError("release signature is invalid") from exc
    if len(raw) != 64 or base64.b64encode(raw).decode("ascii") != value:
        raise SignatureVerificationError("release signature is invalid")
    return raw


def sign_manifest(manifest: dict, private_key: bytes) -> str:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    if not isinstance(private_key, bytes) or len(private_key) != 32:
        raise ValueError("Ed25519 private key must be exactly 32 bytes")
    signature = Ed25519PrivateKey.from_private_bytes(private_key).sign(
        canonical_manifest_bytes(manifest)
    )
    return base64.b64encode(signature).decode("ascii")


def load_private_key_file_and_identity(path: Path) -> tuple[bytes, tuple[int, int]]:
    """Read one non-symlinked raw private key with an exact 0600 mode."""
    path = Path(path)
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_nlink != 1):
        raise ValueError("signing key must be a regular mode-0600 file with exactly one link")
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    try:
        current = os.fstat(fd)
        if (current.st_dev, current.st_ino) != (info.st_dev, info.st_ino):
            raise ValueError("signing key changed while opening")
        if current.st_nlink != 1:
            raise ValueError("signing key must have exactly one link")
        data = os.read(fd, 33)
    finally:
        os.close(fd)
    if len(data) != 32:
        raise ValueError("signing key must contain exactly 32 bytes")
    return data, (current.st_dev, current.st_ino)


def load_private_key_file(path: Path) -> bytes:
    return load_private_key_file_and_identity(path)[0]


def verify_manifest_signature(
    manifest: dict,
    signature: object,
    public_keys: Mapping[str, bytes],
) -> None:
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    key_id = manifest.get("key_id") if isinstance(manifest, dict) else None
    if not isinstance(key_id, str) or KEY_ID_RE.fullmatch(key_id) is None:
        raise SignatureVerificationError("release signature is invalid")
    public_key = public_keys.get(key_id)
    if not isinstance(public_key, bytes) or len(public_key) != 32:
        raise SignatureVerificationError("release signature is invalid")
    raw_signature = _strict_signature(signature)
    try:
        Ed25519PublicKey.from_public_bytes(public_key).verify(
            raw_signature, canonical_manifest_bytes(manifest)
        )
    except (InvalidSignature, ValueError, TypeError) as exc:
        raise SignatureVerificationError("release signature is invalid") from exc
