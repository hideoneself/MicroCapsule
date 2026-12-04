"""Small, bounded Docker Engine HTTP client using only a local Unix socket.

This transport does not enforce runtime policy; its caller must choose approved
container specifications. Docker log bytes retain their Engine stream framing.
"""

from __future__ import annotations

import http.client
import json
import re
import socket
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import BinaryIO
from urllib.parse import quote, unquote, urlencode


_MAX_RESPONSE_BYTES = 8 * 1024 * 1024
_MAX_ERROR_BYTES = 2048


@dataclass(frozen=True)
class DockerResponse:
    status: int
    headers: Mapping[str, str]
    body: bytes

    def __post_init__(self) -> None:
        object.__setattr__(self, "headers", MappingProxyType(dict(self.headers)))


@dataclass
class DockerEngineError(Exception):
    """Engine failure; code is bounded daemon text or a local failure code.

    A status of zero denotes a transport failure without an HTTP response.
    """

    status: int
    code: str

    def __str__(self) -> str:
        return f"Docker Engine ({self.status}): {self.code}"


class _UnixHTTPConnection(http.client.HTTPConnection):
    def __init__(self, socket_path: str) -> None:
        super().__init__("localhost", timeout=30)
        self.socket_path = socket_path

    def connect(self) -> None:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            sock.settimeout(self.timeout)
            sock.connect(self.socket_path)
        except BaseException:
            sock.close()
            raise
        self.sock = sock


class DockerEngine:
    def __init__(
        self, socket_path: str = "/var/run/docker.sock", api_version: str = "v1.45"
    ) -> None:
        if not re.fullmatch(r"v[0-9]+\.[0-9]+", api_version):
            raise ValueError("invalid Docker API version")
        self.socket_path = socket_path
        self.api_version = api_version

    def request(
        self,
        method: str,
        path: str,
        *,
        query: dict | None = None,
        json_body: dict | None = None,
        body: BinaryIO | None = None,
        expected: set[int] = {200},
    ) -> DockerResponse:
        """Send one request, closing the socket after reading its bounded result.

        Binary streams are uploaded in chunks without being buffered or closed.
        Unexpected responses read only their first 2 KiB. For those errors,
        ``code`` is the JSON message when parseable, otherwise the decoded prefix.
        """
        self._validate_path(path)
        if json_body is not None and body is not None:
            raise ValueError("json_body and body are mutually exclusive")
        if query:
            path += "?" + urlencode(query, doseq=True)

        headers = {}
        payload = body
        if json_body is not None:
            payload = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
            headers["Content-Length"] = str(len(payload))
        elif body is not None:
            headers["Content-Type"] = "application/x-tar"

        connection = _UnixHTTPConnection(self.socket_path)
        try:
            connection.request(method, path, body=payload, headers=headers)
            response = connection.getresponse()
            if response.status not in expected:
                prefix = response.read(_MAX_ERROR_BYTES)
                code = prefix.decode("utf-8", errors="replace")
                try:
                    error = json.loads(prefix)
                except (ValueError, UnicodeDecodeError):
                    pass
                else:
                    if isinstance(error, dict) and isinstance(error.get("message"), str):
                        code = error["message"]
                raise DockerEngineError(response.status, code)

            if response.length is not None and response.length > _MAX_RESPONSE_BYTES:
                raise DockerEngineError(response.status, "response_too_large")
            result = response.read(_MAX_RESPONSE_BYTES + 1)
            if len(result) > _MAX_RESPONSE_BYTES:
                raise DockerEngineError(response.status, "response_too_large")
            if response.length:
                raise DockerEngineError(response.status, "incomplete_response")
            return DockerResponse(response.status, dict(response.getheaders()), result)
        except (OSError, http.client.HTTPException) as exc:
            raise DockerEngineError(0, "transport_error") from exc
        finally:
            connection.close()

    def _validate_path(self, path: str) -> None:
        if not path.startswith(f"/{self.api_version}/"):
            raise ValueError("path must be within the configured Docker API version")
        if any(ord(char) <= 32 or ord(char) == 127 for char in path):
            raise ValueError("control characters and spaces are not allowed in paths")
        if "?" in path or "#" in path or "\\" in unquote(path):
            raise ValueError("path must not contain query, fragment or backslash")
        if any(part in (".", "..") for part in unquote(path).split("/")):
            raise ValueError("path traversal is not allowed")

    def _path(self, resource: str, identifier: str, suffix: str = "") -> str:
        if not identifier:
            raise ValueError("resource identifier must not be empty")
        return f"/{self.api_version}/{resource}/{quote(identifier, safe='')}{suffix}"

    def _json_object(self, response: DockerResponse) -> dict:
        try:
            result = json.loads(response.body)
        except (ValueError, UnicodeDecodeError) as exc:
            raise DockerEngineError(response.status, "invalid_json_response") from exc
        if not isinstance(result, dict):
            raise DockerEngineError(response.status, "invalid_json_response")
        return result

    def create_container(self, config: dict, *, name: str | None = None) -> dict:
        response = self.request(
            "POST",
            f"/{self.api_version}/containers/create",
            query={"name": name} if name is not None else None,
            json_body=config,
            expected={201},
        )
        return self._json_object(response)

    def start_container(self, container_id: str) -> None:
        self.request("POST", self._path("containers", container_id, "/start"), expected={204, 304})

    def stop_container(self, container_id: str, *, timeout: int = 10) -> None:
        if timeout < 0:
            raise ValueError("stop timeout must be nonnegative")
        self.request(
            "POST", self._path("containers", container_id, "/stop"),
            query={"t": timeout}, expected={204, 304},
        )

    def remove_container(self, container_id: str, *, force: bool = False) -> None:
        self.request(
            "DELETE", self._path("containers", container_id),
            query={"force": int(force)}, expected={204},
        )

    def inspect_container(self, container_id: str) -> dict:
        return self._json_object(self.request("GET", self._path("containers", container_id, "/json")))

    def container_logs(self, container_id: str, *, tail: int = 1000) -> bytes:
        if tail < 0:
            raise ValueError("log tail must be nonnegative")
        return self.request(
            "GET", self._path("containers", container_id, "/logs"),
            query={"stdout": 1, "stderr": 1, "tail": tail},
        ).body

    def load_image(self, body: BinaryIO) -> DockerResponse:
        return self.request("POST", f"/{self.api_version}/images/load", body=body)

    def inspect_image(self, image: str) -> dict:
        return self._json_object(self.request("GET", self._path("images", image, "/json")))


__all__ = ["DockerEngine", "DockerEngineError", "DockerResponse"]
