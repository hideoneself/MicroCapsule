"""Root-owned release trust store and strict format-2 verification."""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import logging
import os
import re
import stat
import datetime
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Mapping

from app.services.release_signing import KEY_ID_RE, canonical_manifest_bytes, verify_manifest_signature

logger = logging.getLogger("microcapsule.release_trust")
DEFAULT_TRUST_DIR = Path("/etc/microcapsule/release-trust")
_HEX64 = re.compile(r"[0-9a-f]{64}\Z")
_ASSET = re.compile(r"[A-Za-z0-9._-]{1,64}\Z")
_RELEASE_FIELD = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,63}\Z")
_FIELDS = {"format", "version", "commit", "built_at", "asset_version", "migration_head",
           "key_id", "ubuntu", "python", "files"}
_PROTECTED_TOP = {"apps", "data", "uploads", "logs", "backups", "venv", ".venv", ".git",
                  "config.ini", "wheels", "runtime-debs", "trust", "release-trust", "etc"}


class ReleaseVerificationError(ValueError):
    """Public constant-shape verification failure."""

    def __init__(self):
        super().__init__("发布包验证失败")


def _fail(reason: str) -> None:
    logger.warning("release verification failed code=%s", reason)
    raise ReleaseVerificationError()


def _decode_public(value: str) -> bytes:
    try:
        raw = base64.b64decode(value.strip(), validate=True)
    except (ValueError, binascii.Error):
        _fail("malformed_public_key")
    if len(raw) != 32 or base64.b64encode(raw).decode("ascii") != value.strip():
        _fail("malformed_public_key")
    return raw


@dataclass(frozen=True)
class TrustStore:
    keys: Mapping[str, bytes]
    root: Path

    @classmethod
    def load(cls, path: Path, *, expected_uid: int = 0) -> "TrustStore":
        root = Path(path)
        try:
            info = root.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != expected_uid or stat.S_IMODE(info.st_mode) & 0o022:
                _fail("unsafe_trust_directory")
            keys = {}
            for entry in sorted(root.iterdir(), key=lambda item: item.name):
                if entry.suffix != ".pub" or KEY_ID_RE.fullmatch(entry.stem) is None:
                    _fail("unexpected_trust_entry")
                item = entry.lstat()
                if (not stat.S_ISREG(item.st_mode) or item.st_uid != expected_uid or item.st_nlink != 1
                        or stat.S_IMODE(item.st_mode) & 0o022):
                    _fail("unsafe_trust_key")
                fd = os.open(entry, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
                try:
                    opened = os.fstat(fd)
                    if ((opened.st_dev, opened.st_ino, opened.st_uid, opened.st_mode, opened.st_nlink, opened.st_size)
                            != (item.st_dev, item.st_ino, item.st_uid, item.st_mode, item.st_nlink, item.st_size)):
                        _fail("trust_key_changed")
                    raw_text = os.read(fd, 256)
                    if os.read(fd, 1):
                        _fail("oversize_trust_key")
                finally:
                    os.close(fd)
                try:
                    text = raw_text.decode("ascii")
                except UnicodeDecodeError:
                    _fail("malformed_public_key")
                keys[entry.stem] = _decode_public(text)
        except ReleaseVerificationError:
            raise
        except OSError:
            _fail("trust_store_unavailable")
        if not keys:
            _fail("empty_trust_store")
        return cls(MappingProxyType(keys), root)


@dataclass(frozen=True)
class VerifiedRelease:
    version: str
    commit: str
    built_at: str
    asset_version: str
    migration_head: str
    key_id: str
    files: Mapping[str, str]
    manifest: Mapping[str, object]


def _freeze(value):
    if isinstance(value, dict):
        return MappingProxyType({key: _freeze(item) for key, item in value.items()})
    if isinstance(value, list):
        return tuple(_freeze(item) for item in value)
    return value


def _strict_json(data: bytes) -> dict:
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                _fail("duplicate_manifest_key")
            result[key] = value
        return result
    try:
        value = json.loads(data.decode("utf-8"), object_pairs_hook=pairs,
                           parse_constant=lambda _value: _fail("nonfinite_manifest_number"))
    except ReleaseVerificationError:
        raise
    except (UnicodeError, json.JSONDecodeError, TypeError, ValueError):
        _fail("invalid_manifest_json")
    if not isinstance(value, dict):
        _fail("invalid_manifest_shape")
    return value


def _safe_release_path(value: object, *, allow_bootstrap_dependencies: bool = False) -> str:
    from pathlib import PurePosixPath
    if not isinstance(value, str) or not value or "\\" in value or value.startswith("/"):
        _fail("unsafe_inventory_path")
    parts = PurePosixPath(value).parts
    if not parts or any(part in ("", ".", "..") or part.startswith(".") for part in parts):
        _fail("unsafe_inventory_path")
    bootstrap_dependency = allow_bootstrap_dependencies and parts[0] == "wheels" and len(parts) > 1
    if (parts[0] in _PROTECTED_TOP and not bootstrap_dependency) or parts[:2] == ("deploy", "systemd"):
        _fail("protected_inventory_path")
    if value.endswith((".service", ".path", ".socket", ".timer")):
        _fail("systemd_inventory_path")
    return "/".join(parts)


def verify_release(stage: Path, trust_store: TrustStore, *,
                   allow_bootstrap_dependencies: bool = False,
                   managed_links: Mapping[str, str] | None = None,
                   signature_verifier=verify_manifest_signature) -> VerifiedRelease:
    root = Path(stage)
    try:
        root_info = root.lstat()
        if not stat.S_ISDIR(root_info.st_mode):
            _fail("invalid_stage")
        actual = set()
        links = set()
        for path in root.rglob("*"):
            info = path.lstat()
            relative = path.relative_to(root).as_posix()
            if managed_links is not None and relative in managed_links:
                if not stat.S_ISLNK(info.st_mode) or path.readlink() != Path("../..") / managed_links[relative]:
                    _fail("invalid_managed_link")
                links.add(relative)
                continue
            if managed_links is not None and relative == ".installed.json":
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    _fail("invalid_installation_metadata")
                continue
            if stat.S_ISLNK(info.st_mode) or (not stat.S_ISDIR(info.st_mode) and not stat.S_ISREG(info.st_mode)):
                _fail("unsafe_staged_type")
            if stat.S_ISREG(info.st_mode):
                actual.add(relative)
        if managed_links is not None and links != set(managed_links):
            _fail("missing_managed_links")
        if "release.json" not in actual or "release.sig" not in actual:
            _fail("missing_release_metadata")
        manifest_bytes = (root / "release.json").read_bytes()
        if len(manifest_bytes) > 1024 * 1024:
            _fail("manifest_too_large")
        manifest = _strict_json(manifest_bytes)
        if canonical_manifest_bytes(manifest) != manifest_bytes:
            _fail("noncanonical_manifest")
        if set(manifest) != _FIELDS or manifest.get("format") != 2:
            _fail("unsupported_manifest")
        for field in ("version", "commit", "migration_head"):
            if not isinstance(manifest.get(field), str) or _RELEASE_FIELD.fullmatch(manifest[field]) is None:
                _fail("invalid_manifest_field")
        built_at = manifest.get("built_at")
        if not isinstance(built_at, str) or not built_at.endswith("Z"):
            _fail("invalid_manifest_field")
        try:
            datetime.datetime.fromisoformat(built_at[:-1] + "+00:00")
        except ValueError:
            _fail("invalid_manifest_field")
        if manifest.get("ubuntu") != "24.04" or manifest.get("python") != "3.12":
            _fail("incompatible_release")
        if not isinstance(manifest.get("asset_version"), str) or _ASSET.fullmatch(manifest["asset_version"]) is None:
            _fail("invalid_asset_version")
        key_id = manifest.get("key_id")
        if not isinstance(key_id, str) or KEY_ID_RE.fullmatch(key_id) is None or key_id not in trust_store.keys:
            _fail("untrusted_key")
        hashes = manifest.get("files")
        if not isinstance(hashes, dict) or not 1 <= len(hashes) <= 10000:
            _fail("invalid_inventory")
        checked = {}
        for name, digest in hashes.items():
            rel = _safe_release_path(name, allow_bootstrap_dependencies=allow_bootstrap_dependencies)
            if rel != name or not isinstance(digest, str) or _HEX64.fullmatch(digest) is None:
                _fail("invalid_inventory")
            checked[rel] = digest
        if set(checked) != actual - {"release.json", "release.sig"}:
            _fail("inventory_mismatch")
        signature_path = root / "release.sig"
        if signature_path.stat().st_size != 88:
            _fail("invalid_signature_size")
        signature = signature_path.read_text(encoding="ascii")
        signature_verifier(manifest, signature, trust_store.keys)
        for rel, digest in checked.items():
            with (root / rel).open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
                    _fail("content_hash_mismatch")
    except ReleaseVerificationError:
        raise
    except Exception:
        _fail("verification_error")
    return VerifiedRelease(
        version=manifest["version"], commit=manifest["commit"], built_at=manifest["built_at"],
        asset_version=manifest["asset_version"], migration_head=manifest["migration_head"],
        key_id=key_id, files=MappingProxyType(dict(checked)), manifest=_freeze(manifest),
    )
