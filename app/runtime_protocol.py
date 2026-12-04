"""Authenticated request helpers for the privileged runtime agent boundary."""

from __future__ import annotations

import hashlib
import hmac
import re
import threading
from collections import OrderedDict
from collections.abc import Mapping


TIMESTAMP_HEADER = "X-Microcapsule-Timestamp"
REQUEST_ID_HEADER = "X-Microcapsule-Request-Id"
SIGNATURE_HEADER = "X-Microcapsule-Signature"

MAX_REQUEST_ID_LENGTH = 128
MAX_BODY_SIZE = 1024 * 1024
MAX_REPLAY_ENTRIES = 4096
TIMESTAMP_WINDOW_SECONDS = 30
_SIGNATURE_RE = re.compile(r"[0-9a-f]{64}\Z")


class ProtocolError(ValueError):
    """A runtime request failed authentication or protocol validation."""


def _canonical_bytes(
    method: str, path: str, timestamp: int, request_id: str, body: bytes
) -> bytes:
    return b"\n".join(
        (
            method.upper().encode(),
            path.encode(),
            str(timestamp).encode(),
            request_id.encode(),
            hashlib.sha256(body).hexdigest().encode(),
        )
    )


def sign_request(
    secret: bytes,
    method: str,
    path: str,
    timestamp: int,
    request_id: str,
    body: bytes,
) -> str:
    """Return the lowercase hexadecimal HMAC-SHA256 request signature."""
    digest = hmac.new(
        secret,
        _canonical_bytes(method, path, timestamp, request_id, body),
        hashlib.sha256,
    )
    return digest.hexdigest()


class ReplayCache:
    """Thread-safe FIFO replay cache with time-based expiry and a hard size cap."""

    def __init__(self, ttl_seconds: int = 60, max_entries: int = 4096) -> None:
        if ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be positive")
        if max_entries <= 0:
            raise ValueError("max_entries must be positive")
        self.ttl_seconds = ttl_seconds
        self.max_entries = min(max_entries, MAX_REPLAY_ENTRIES)
        self._entries: OrderedDict[str, int] = OrderedDict()
        self._lock = threading.Lock()

    def accept(self, request_id: str, timestamp: int, now: int) -> bool:
        """Record a previously unseen ID; return False for a live duplicate."""
        del timestamp  # Freshness is checked by verify_request before calling us.
        with self._lock:
            expired = [
                key
                for key, accepted_at in self._entries.items()
                if now - accepted_at > self.ttl_seconds
            ]
            for key in expired:
                del self._entries[key]

            if request_id in self._entries:
                return False

            while len(self._entries) >= self.max_entries:
                self._entries.popitem(last=False)
            self._entries[request_id] = now
            return True


def _headers_case_insensitive(headers: Mapping[str, str]) -> dict[str, str]:
    result: dict[str, str] = {}
    for name, value in headers.items():
        normalized = name.lower()
        if normalized in result:
            raise ProtocolError("duplicate protocol header")
        result[normalized] = value
    return result


def verify_request(
    secret: bytes,
    method: str,
    path: str,
    headers: Mapping[str, str],
    body: bytes,
    now: int,
    replay_cache: ReplayCache,
) -> None:
    """Validate a signed request and register its request ID against replay."""
    if not isinstance(body, bytes):
        raise ProtocolError("request body must be bytes")
    if len(body) > MAX_BODY_SIZE:
        raise ProtocolError("request body exceeds 1 MiB")

    normalized = _headers_case_insensitive(headers)
    try:
        timestamp_text = normalized[TIMESTAMP_HEADER.lower()]
        request_id = normalized[REQUEST_ID_HEADER.lower()]
        signature = normalized[SIGNATURE_HEADER.lower()]
    except KeyError as exc:
        raise ProtocolError("missing protocol header") from exc

    if not timestamp_text or not timestamp_text.isascii() or not timestamp_text.isdecimal():
        raise ProtocolError("invalid timestamp")
    try:
        timestamp = int(timestamp_text)
    except ValueError as exc:
        raise ProtocolError("invalid timestamp") from exc
    if timestamp_text != str(timestamp):
        raise ProtocolError("timestamp is not canonical")
    if abs(now - timestamp) > TIMESTAMP_WINDOW_SECONDS:
        raise ProtocolError("request timestamp outside allowed window")
    if not request_id or len(request_id) > MAX_REQUEST_ID_LENGTH:
        raise ProtocolError("invalid request ID")
    if not isinstance(signature, str) or not _SIGNATURE_RE.fullmatch(signature):
        raise ProtocolError("invalid signature encoding")

    expected = sign_request(secret, method, path, timestamp, request_id, body)
    if not hmac.compare_digest(signature, expected):
        raise ProtocolError("signature verification failed")
    if not replay_cache.accept(request_id, timestamp, now):
        raise ProtocolError("request ID has already been used")


__all__ = [
    "MAX_BODY_SIZE",
    "MAX_REQUEST_ID_LENGTH",
    "MAX_REPLAY_ENTRIES",
    "REQUEST_ID_HEADER",
    "SIGNATURE_HEADER",
    "TIMESTAMP_HEADER",
    "ProtocolError",
    "ReplayCache",
    "sign_request",
    "verify_request",
]
