"""Validation and extraction helpers for OCI microapplication bundles.

An OCI bundle is deliberately small: it contains exactly ``config.json`` and
``image.tar``.  Keeping the archive parser here independent from API modules
lets upload handlers validate an untrusted bundle before they touch storage.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import math
import os
import re
import stat
import tempfile
import zipfile


APP_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")

# Retain the existing generic ZIP protections.  The exact two-member rule is
# additionally enforced below, but these limits are checked first so archive
# metadata cannot be abused to bypass the established safeguards.
MAX_BUNDLE_UNCOMPRESSED_BYTES = 512 * 1024 * 1024
MAX_BUNDLE_FILE_COUNT = 5000
MAX_BUNDLE_COMPRESSION_RATIO = 1000
_REQUIRED_MEMBERS = frozenset(("config.json", "image.tar"))

# A deliberately narrow Docker/OCI reference subset: lower-case repository
# components, an optional DNS-like registry (and port), an optional tag, and
# an optional sha256 digest.  It excludes shell syntax, whitespace, and
# non-ASCII characters before the regular expression is evaluated.
_IMAGE_REF_RE = re.compile(
    r"^(?:(?P<registry>"
    r"(?:localhost|[a-z0-9](?:[a-z0-9-]*[a-z0-9])?"
    r"(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+)"
    r"(?::(?P<registry_port>[0-9]{1,5}))?)/)?"
    r"[a-z0-9]+(?:[._-][a-z0-9]+)*(?:/[a-z0-9]+(?:[._-][a-z0-9]+)*)*"
    r"(?::[A-Za-z0-9_][A-Za-z0-9_.-]{0,127})?"
    r"(?:@sha256:[a-f0-9]{64})?$"
)


class ContainerBundleError(ValueError):
    """Raised when an OCI bundle is malformed or unsafe."""


@dataclass(frozen=True)
class ContainerBundleConfig:
    """Trusted OCI bundle metadata returned after complete validation."""

    app_id: str
    name: str
    version: str
    description: str
    image_ref: str
    container_port: int
    max_memory_mb: int
    max_cpu: float
    read_only: bool


def _is_symlink(info: zipfile.ZipInfo) -> bool:
    return stat.S_IFMT(info.external_attr >> 16) == stat.S_IFLNK


def _check_zip_limits(infos: list[zipfile.ZipInfo]) -> None:
    if len(infos) > MAX_BUNDLE_FILE_COUNT:
        raise ContainerBundleError("bundle file count exceeds the allowed limit")

    total_size = 0
    for info in infos:
        total_size += info.file_size
        if info.file_size and not info.compress_size:
            raise ContainerBundleError(
                "bundle compression ratio is invalid for a non-empty member"
            )
        if (
            info.compress_size
            and info.file_size > info.compress_size * MAX_BUNDLE_COMPRESSION_RATIO
        ):
            raise ContainerBundleError(
                f"bundle compression ratio is too high: {info.filename}"
            )

    if total_size > MAX_BUNDLE_UNCOMPRESSED_BYTES:
        raise ContainerBundleError("bundle total size exceeds the allowed limit")


def _check_members(infos: list[zipfile.ZipInfo]) -> None:
    names = []
    for info in infos:
        name = info.filename
        normalized = name.replace("\\", "/")
        if (
            normalized.startswith("/")
            or normalized.startswith("//")
            or ".." in normalized.split("/")
        ):
            raise ContainerBundleError("bundle member path is unsafe")
        if _is_symlink(info):
            raise ContainerBundleError(f"bundle member is a symlink: {name}")
        names.append(name)

    if len(names) != len(_REQUIRED_MEMBERS) or set(names) != _REQUIRED_MEMBERS:
        raise ContainerBundleError(
            "bundle must contain exactly config.json and image.tar"
        )


def _required_string(config: dict, key: str, max_length: int) -> str:
    value = config.get(key)
    if not isinstance(value, str) or not value.strip() or len(value) > max_length:
        raise ContainerBundleError(f"config.json field {key} is invalid")
    return value


def _required_int(config: dict, key: str, minimum: int, maximum: int) -> int:
    value = config.get(key)
    if (
        not isinstance(value, int)
        or isinstance(value, bool)
        or value < minimum
        or value > maximum
    ):
        raise ContainerBundleError(f"config.json field {key} is invalid")
    return value


def _reject_json_constant(value: str) -> None:
    raise ValueError(f"non-standard JSON constant: {value}")


def _parse_config(config_bytes: bytes) -> ContainerBundleConfig:
    try:
        config = json.loads(
            config_bytes.decode("utf-8"), parse_constant=_reject_json_constant
        )
    except (UnicodeDecodeError, ValueError) as exc:
        raise ContainerBundleError("config.json is malformed") from exc

    if not isinstance(config, dict):
        raise ContainerBundleError("config.json must contain an object")

    app_id = _required_string(config, "app_id", 64)
    if not APP_ID_RE.fullmatch(app_id):
        raise ContainerBundleError("config.json field app_id is invalid")

    name = _required_string(config, "name", 128)
    version = _required_string(config, "version", 128)

    description = config.get("description", "")
    if not isinstance(description, str) or len(description) > 4096:
        raise ContainerBundleError("config.json field description is invalid")

    if config.get("runtime") != "oci":
        raise ContainerBundleError("config.json field runtime must be oci")

    image_ref = _required_string(config, "image", 512)
    if any(character.isspace() or ord(character) < 32 for character in image_ref):
        raise ContainerBundleError("config.json field image is invalid")
    image_match = _IMAGE_REF_RE.fullmatch(image_ref)
    if image_match is None:
        raise ContainerBundleError("config.json field image is invalid")
    registry_port = image_match.group("registry_port")
    if registry_port is not None and int(registry_port) > 65535:
        raise ContainerBundleError("config.json field image is invalid")

    container_port = _required_int(config, "container_port", 1, 65535)
    max_memory_mb = _required_int(config, "max_memory_mb", 64, 32768)

    max_cpu = config.get("max_cpu")
    if (
        not isinstance(max_cpu, (int, float))
        or isinstance(max_cpu, bool)
        or not math.isfinite(max_cpu)
        or max_cpu < 0.1
        or max_cpu > 64
    ):
        raise ContainerBundleError("config.json field max_cpu is invalid")

    read_only = config.get("read_only")
    if not isinstance(read_only, bool):
        raise ContainerBundleError("config.json field read_only is invalid")

    return ContainerBundleConfig(
        app_id=app_id,
        name=name,
        version=version,
        description=description,
        image_ref=image_ref,
        container_port=container_port,
        max_memory_mb=max_memory_mb,
        max_cpu=float(max_cpu),
        read_only=read_only,
    )


def _validate_open_bundle(bundle: zipfile.ZipFile) -> ContainerBundleConfig:
    infos = bundle.infolist()
    _check_zip_limits(infos)
    _check_members(infos)
    try:
        config_bytes = bundle.read("config.json")
    except (KeyError, RuntimeError, zipfile.BadZipFile) as exc:
        raise ContainerBundleError("config.json cannot be read") from exc
    return _parse_config(config_bytes)


def validate_container_bundle(path: str) -> ContainerBundleConfig:
    """Validate a bundle without extracting any member to the filesystem."""
    try:
        with zipfile.ZipFile(path, "r") as bundle:
            return _validate_open_bundle(bundle)
    except ContainerBundleError:
        raise
    except (OSError, zipfile.BadZipFile) as exc:
        raise ContainerBundleError("bundle is not a valid ZIP file") from exc


def extract_container_image(path: str, target_tar: str, *, readable_gid: int | None = None) -> None:
    """Stream ``image.tar`` to ``target_tar`` through an atomic replacement."""
    target_dir = os.path.dirname(os.path.abspath(target_tar))
    temp_path = None
    try:
        with zipfile.ZipFile(path, "r") as bundle:
            _validate_open_bundle(bundle)
            descriptor, temp_path = tempfile.mkstemp(
                prefix=f".{os.path.basename(target_tar)}.", suffix=".tmp", dir=target_dir
            )
            with os.fdopen(descriptor, "wb") as destination, bundle.open(
                "image.tar", "r"
            ) as source:
                while True:
                    chunk = source.read(1024 * 1024)
                    if not chunk:
                        break
                    destination.write(chunk)
                if readable_gid is not None:
                    # Publish least-privilege shared-service access atomically.
                    os.fchown(destination.fileno(), -1, readable_gid)
                    os.fchmod(destination.fileno(), 0o640)
                destination.flush()
                os.fsync(destination.fileno())
        os.replace(temp_path, target_tar)
        temp_path = None
    except ContainerBundleError:
        raise
    except (OSError, RuntimeError, KeyError, zipfile.BadZipFile) as exc:
        raise ContainerBundleError("container image extraction failed") from exc
    finally:
        if temp_path is not None:
            try:
                os.remove(temp_path)
            except FileNotFoundError:
                pass
