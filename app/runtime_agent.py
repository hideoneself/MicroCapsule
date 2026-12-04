"""Unix-only authenticated ASGI service for the restricted Docker runtime.

Run ``python -m app.runtime_agent``; deployment supplies MICROCAPSULE_INSTANCE_ID,
MICROCAPSULE_APPS_ROOT, MICROCAPSULE_NETWORK_NAME, MICROCAPSULE_RUNNER_IMAGE and
MICROCAPSULE_AGENT_SECRET_FILE. The secret file must contain at least 32 bytes.
The HMAC path is the raw request target, including any log query string.
"""
from __future__ import annotations

import argparse
import asyncio
from collections import deque
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import stat
import tarfile
import threading
import time
from urllib.parse import parse_qsl, quote

from app.docker_engine import DockerEngine, DockerEngineError
from app.runtime_agent_policy import (RuntimePolicy, PolicyError, strict_fields, validate_digest,
                                      canonical_image_reference, validate_image_reference, mutation_condition)
from app.runtime_protocol import (MAX_BODY_SIZE, TIMESTAMP_HEADER, REQUEST_ID_HEADER,
                                  SIGNATURE_HEADER, ProtocolError, ReplayCache, verify_request)

DEFAULT_SOCKET = "/run/microcapsule-agent/agent.sock"
MAX_LOG_BYTES = 64 * 1024
MAX_LOG_LINES = 1000
ARCHIVE_BASENAME = "image.tar"
MAX_ARCHIVE_BYTES = 4 * 1024**3


class AgentError(Exception):
    def __init__(self, status: int, code: str):
        self.status = status
        self.code = code


def _json(raw: bytes):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError("duplicate key")
            result[key] = value
        return result
    def invalid_constant(value):
        raise ValueError("nonfinite number")
    try:
        return json.loads(raw, object_pairs_hook=pairs, parse_constant=invalid_constant)
    except (ValueError, UnicodeDecodeError, RecursionError) as exc:
        raise PolicyError("invalid_request") from exc


def _preflight_tar(source):
    """Bound raw extension records before tarfile can allocate their payloads.

    Only standard regular/directory and bounded PAX/GNU name records are
    supported. PAX size overrides and sparse encodings are rejected so this
    header walk and the subsequent parser cannot disagree about record offsets.
    """
    source.seek(0, os.SEEK_END)
    total = source.tell()
    source.seek(0)
    records = extension_bytes = consecutive_extensions = 0
    extension_types = {tarfile.XHDTYPE, tarfile.XGLTYPE, tarfile.SOLARIS_XHDTYPE,
                       tarfile.GNUTYPE_LONGNAME, tarfile.GNUTYPE_LONGLINK}
    while True:
        header = source.read(512)
        if len(header) != 512:
            raise PolicyError("invalid_archive")
        if header == b"\0" * 512:
            if source.read(512) != b"\0" * 512:
                raise PolicyError("invalid_archive")
            while source.tell() < total:
                if any(source.read(min(MAX_BODY_SIZE, total - source.tell()))):
                    raise PolicyError("invalid_archive")
            source.seek(0)
            return
        records += 1
        if records > 10000:
            raise PolicyError("invalid_archive")
        try:
            member = tarfile.TarInfo.frombuf(header, encoding="utf-8", errors="strict")
        except (tarfile.HeaderError, UnicodeDecodeError, ValueError):
            raise PolicyError("invalid_archive") from None
        padded = (member.size + 511) // 512 * 512
        if member.size < 0 or source.tell() + padded > total:
            raise PolicyError("invalid_archive")
        if member.type in extension_types:
            consecutive_extensions += 1
            extension_bytes += padded
            if padded > MAX_BODY_SIZE or extension_bytes > MAX_BODY_SIZE or consecutive_extensions > 8:
                raise PolicyError("invalid_archive")
            payload = source.read(padded)[:member.size]
            if member.type in {tarfile.XHDTYPE, tarfile.XGLTYPE, tarfile.SOLARIS_XHDTYPE}:
                position = 0
                while position < len(payload):
                    space = payload.find(b" ", position)
                    length_text = payload[position:space]
                    if space < 0 or not re.fullmatch(rb"[1-9][0-9]{0,6}", length_text):
                        raise PolicyError("invalid_archive")
                    end = position + int(length_text)
                    if end > len(payload) or end <= space + 2 or payload[end - 1:end] != b"\n":
                        raise PolicyError("invalid_archive")
                    key, equals, _ = payload[space + 1:end - 1].partition(b"=")
                    if not equals or not key or key == b"size" or b"sparse" in key.lower() or key == b"SCHILY.realsize":
                        raise PolicyError("invalid_archive")
                    position = end
        else:
            consecutive_extensions = 0
            if member.type not in {tarfile.REGTYPE, tarfile.AREGTYPE, tarfile.DIRTYPE} or (member.isdir() and member.size):
                raise PolicyError("invalid_archive")
            source.seek(padded, os.SEEK_CUR)


class RuntimeAgent:
    def __init__(self, policy: RuntimePolicy, engine: DockerEngine, secret: bytes):
        if not isinstance(secret, bytes) or len(secret) < 32:
            raise PolicyError("invalid_configuration")
        self.policy, self.engine, self.secret = policy, engine, secret
        self.replays = ReplayCache()
        self.auth_lock = threading.Lock()
        self.admissions = deque()
        # Keep inspect/modify sequences serialized inside this process. Mutations
        # always address the inspected immutable ID, never the reusable name.
        self.lock = threading.Lock()

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            while True:
                message = await receive()
                if message["type"] == "lifespan.startup":
                    await send({"type": "lifespan.startup.complete"})
                elif message["type"] == "lifespan.shutdown":
                    await send({"type": "lifespan.shutdown.complete"})
                    return
        if scope["type"] != "http":
            await send({"type": "websocket.close", "code": 1008})
            return
        try:
            # Uvicorn's Unix server has server=None; an IP tuple means somebody
            # bypassed the supported launcher and exposed this app on TCP.
            if scope.get("server") is not None:
                raise AgentError(403, "unix_socket_required")
            headers = {}
            protected = {h.lower() for h in (TIMESTAMP_HEADER, REQUEST_ID_HEADER, SIGNATURE_HEADER)}
            for key, value in scope.get("headers", []):
                name = key.decode("latin1").lower()
                if name in headers and name in protected | {"content-length"}:
                    raise AgentError(401, "authentication_failed")
                headers[name] = value.decode("latin1")
            if "content-length" in headers:
                try:
                    length = int(headers["content-length"])
                except ValueError:
                    raise AgentError(400, "invalid_request") from None
                if length < 0:
                    raise AgentError(400, "invalid_request")
                if length > MAX_BODY_SIZE:
                    raise AgentError(413, "request_too_large")
            body = bytearray()
            while True:
                event = await receive()
                if event["type"] == "http.disconnect":
                    return
                chunk = event.get("body", b"")
                if len(body) + len(chunk) > MAX_BODY_SIZE:
                    raise AgentError(413, "request_too_large")
                body.extend(chunk)
                if not event.get("more_body", False):
                    break
            path = scope["path"]
            raw_path = scope.get("raw_path", path.encode())
            if raw_path != path.encode() or not path.isascii():
                raise AgentError(400, "invalid_request")
            query = scope.get("query_string", b"").decode("ascii")
            target = path + ("?" + query if query else "")
            self.authenticate(scope["method"], target, headers, bytes(body))
            data = _json(bytes(body)) if body else {}
            if not isinstance(data, dict):
                raise PolicyError("invalid_request")
            result = await asyncio.to_thread(self.dispatch, scope["method"], path, query, data)
            status = 200
        except ProtocolError:
            status, result = 401, {"error": "authentication_failed"}
        except PolicyError as exc:
            code = str(exc)
            status = 409 if code == "ownership_conflict" else 400
            result = {"error": code}
        except AgentError as exc:
            status, result = exc.status, {"error": exc.code}
        except DockerEngineError as exc:
            status = 404 if exc.status == 404 else 502
            result = {"error": "runtime_not_found" if status == 404 else "runtime_unavailable"}
        except Exception:
            # Do not serialize exception text, daemon diagnostics, paths or env.
            status, result = 500, {"error": "agent_error"}
        payload = json.dumps(result, ensure_ascii=True, separators=(",", ":")).encode()
        await send({"type": "http.response.start", "status": status,
                    "headers": [(b"content-type", b"application/json"),
                                (b"content-length", str(len(payload)).encode()),
                                (b"cache-control", b"no-store")]})
        await send({"type": "http.response.body", "body": payload})

    def authenticate(self, method, target, headers, body):
        # The shared protocol cache evicts at capacity. Reject new admissions
        # before it fills so no live signature can become replayable by eviction.
        with self.auth_lock:
            now = int(time.time())
            while self.admissions and now - self.admissions[0] > self.replays.ttl_seconds:
                self.admissions.popleft()
            if len(self.admissions) >= self.replays.max_entries:
                raise AgentError(429, "authentication_capacity")
            verify_request(self.secret, method, target, headers, body, now, self.replays)
            self.admissions.append(now)

    def inspect_owned(self, app_id, *, preparing=False, missing_ok=False):
        try:
            inspected = self.engine.inspect_container(self.policy.container_name(app_id, preparing=preparing))
        except DockerEngineError as exc:
            if missing_ok and exc.status == 404:
                return None
            raise
        self.policy.require_owner(app_id, inspected)
        return inspected

    def dispatch(self, method, path, query, data):
        with self.lock:
            if path == "/v1/health" and method == "GET":
                strict_fields(data, set())
                if query:
                    raise PolicyError("invalid_request")
                return {"ok": True}
            if path == "/v1/images/import" and method == "POST":
                if query:
                    raise PolicyError("invalid_request")
                return self.import_image(data)
            match = re.fullmatch(r"/v1/apps/([^/]+)(?:/(prepare|start|stop|status|logs))?", path)
            if not match:
                raise AgentError(404, "not_found")
            app_id, action = match.groups()
            self.policy.validate_app_id(app_id)
            expected_method = {None: "DELETE", "prepare": "POST", "start": "POST", "stop": "POST",
                               "status": "GET", "logs": "GET"}[action]
            if method != expected_method:
                raise AgentError(405, "method_not_allowed")
            if query and action != "logs":
                raise PolicyError("invalid_request")
            if action in {"prepare", "start"}:
                return self.launch(app_id, data, preparing=action == "prepare")
            expected_id = None
            if action in {'stop', None}:
                expected_id = mutation_condition(data)
            else:
                strict_fields(data, set())
            limit = MAX_LOG_LINES
            if action == "logs":
                try:
                    pairs = parse_qsl(query, keep_blank_values=True, strict_parsing=True, max_num_fields=1)
                except ValueError:
                    raise PolicyError("invalid_request") from None
                if pairs:
                    if len(pairs) != 1 or pairs[0][0] != "limit" or not re.fullmatch(r"[1-9][0-9]{0,3}", pairs[0][1]):
                        raise PolicyError("invalid_request")
                    limit = int(pairs[0][1])
                    if limit > MAX_LOG_LINES:
                        raise PolicyError("invalid_request")
            inspected = self.inspect_owned(app_id)
            identifier = self.policy.require_owner(app_id, inspected)
            if expected_id is not None and identifier != expected_id:
                raise AgentError(409, 'container_identity_conflict')
            if action == "stop":
                self.engine.stop_container(identifier)
                return {"stopped": True}
            if action is None:
                self.engine.remove_container(identifier)
                return {"removed": True}
            if action == "status":
                return self.status(app_id, inspected)
            raw = self.engine.container_logs(identifier, tail=limit)
            if len(raw) > MAX_LOG_BYTES:
                raise AgentError(413, "logs_too_large")
            return {"logs": self.decode_logs(raw)}

    def verify_network(self):
        response = self.engine.request("GET", f"/{self.engine.api_version}/networks/{quote(self.policy.network_name, safe='')}")
        network = _json(response.body)
        if not isinstance(network, dict) or network.get("Name") != self.policy.network_name or network.get("Internal") is not True or network.get("Driver") != "bridge" or network.get("Scope") != "local":
            raise AgentError(409, "network_policy_conflict")
        identifier = network.get("Id")
        if not isinstance(identifier, str) or not re.fullmatch(r"[a-f0-9]{64}", identifier):
            raise AgentError(409, "network_policy_conflict")
        return identifier

    def verify_image(self, reference, digest=None):
        inspected = self.engine.inspect_image(reference)
        if digest is not None:
            tags = inspected.get("RepoTags")
            if (inspected.get("Id") != digest or not isinstance(tags, list) or
                    not any(isinstance(tag, str) and canonical_image_reference(tag) == canonical_image_reference(reference) for tag in tags)):
                raise AgentError(409, "image_policy_conflict")
        config = inspected.get("Config")
        if not isinstance(config, dict) or config.get("Volumes"):
            raise AgentError(409, "image_policy_conflict")
        identifier = inspected.get("Id")
        try:
            validate_digest(identifier)
        except PolicyError:
            raise AgentError(409, "image_policy_conflict") from None
        return identifier

    def launch(self, app_id, data, *, preparing):
        config = self.policy.container_config(app_id, data, preparing=preparing)
        inspected = self.inspect_owned(app_id, preparing=preparing, missing_ok=True)
        if not preparing:
            network_id = self.verify_network()
            endpoint = config["NetworkingConfig"]["EndpointsConfig"][self.policy.network_name]
            endpoint["NetworkID"] = network_id
            config["NetworkingConfig"]["EndpointsConfig"] = {network_id: endpoint}
            config["HostConfig"]["NetworkMode"] = network_id
            if inspected is not None and self.status(app_id, inspected)["port"] != data["internal_port"]:
                raise AgentError(409, "container_configuration_conflict")
        # Use the inspected immutable image ID; a tag change cannot substitute an
        # unverified image between inspection and container creation.
        image_id = self.verify_image(config["Image"], data.get("expected_digest"))
        config["Image"] = image_id
        if inspected is not None and inspected.get("Image") != image_id:
            raise AgentError(409, "image_policy_conflict")
        if inspected is None:
            self.policy.app_directory(app_id)
            created = self.engine.create_container(config, name=self.policy.container_name(app_id, preparing=preparing))
            identifier = created.get("Id")
            if not isinstance(identifier, str) or not re.fullmatch(r"[a-f0-9]{64}", identifier):
                raise AgentError(502, "runtime_unavailable")
            inspected = self.engine.inspect_container(identifier)
            if self.policy.require_owner(app_id, inspected) != identifier:
                raise PolicyError("ownership_conflict")
        identifier = self.policy.require_owner(app_id, inspected)
        if preparing:
            try:
                self.engine.start_container(identifier)
                response = self.engine.request("POST", f"/{self.engine.api_version}/containers/{identifier}/wait",
                                               query={"condition": "not-running"})
                waited = _json(response.body)
            finally:
                inspected = self.engine.inspect_container(identifier)
                if self.policy.require_owner(app_id, inspected) != identifier:
                    raise PolicyError("ownership_conflict")
                self.engine.stop_container(identifier)
                self.engine.remove_container(identifier)
            if not isinstance(waited, dict) or type(waited.get("StatusCode")) is not int or waited["StatusCode"] != 0 or waited.get("Error"):
                raise AgentError(409, "preparation_failed")
            return {"prepared": True}
        self.engine.start_container(identifier)
        inspected = self.engine.inspect_container(identifier)
        self.policy.require_owner(app_id, inspected)
        return self.status(app_id, inspected)

    def status(self, app_id, inspected):
        state = inspected.get("State", {})
        health = state.get("Health", {}).get("Status")
        recorded = inspected.get("Config", {}).get("Labels", {}).get("io.microcapsule.internal_port", "")
        port = int(recorded) if isinstance(recorded, str) and re.fullmatch(r"[1-9][0-9]{0,4}", recorded) and int(recorded) <= 65535 else None
        return {"container_id": self.policy.require_owner(app_id, inspected),
                "host": self.policy.container_name(app_id), "port": port,
                "running": state.get("Running") is True,
                "healthy": None if health is None else health == "healthy"}

    @staticmethod
    def decode_logs(raw):
        if not raw or raw[0] not in (0, 1, 2):
            return raw.decode("utf-8", errors="replace")
        output = bytearray()
        while raw:
            if len(raw) < 8 or raw[0] not in (0, 1, 2) or raw[1:4] != b"\0\0\0":
                raise AgentError(502, "invalid_log_stream")
            size = int.from_bytes(raw[4:8], "big")
            if size > len(raw) - 8:
                raise AgentError(502, "invalid_log_stream")
            output.extend(raw[8:8 + size])
            raw = raw[8 + size:]
        return output.decode("utf-8", errors="replace")

    def import_image(self, data):
        strict_fields(data, {"app_id", "archive", "expected_ref"}, {"expected_digest"})
        app_id = self.policy.validate_app_id(data["app_id"])
        reference = self.policy.import_reference(app_id, data["expected_ref"])
        destination = self.policy.image_reference(app_id)
        digest = validate_digest(data["expected_digest"]) if "expected_digest" in data else None
        if data["archive"] != ARCHIVE_BASENAME:
            raise PolicyError("invalid_request")
        directory = self.policy.app_directory(app_id)
        archive_path = directory / ARCHIVE_BASENAME
        try:
            fd = os.open(archive_path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as source:
                info = os.fstat(source.fileno())
                if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= MAX_ARCHIVE_BYTES or info.st_nlink != 1:
                    raise PolicyError("invalid_archive")
                # Copy into an anonymous agent-owned file so a concurrently
                # writable app archive cannot change after validation.
                import tempfile
                with tempfile.TemporaryFile() as stable:
                    remaining = info.st_size
                    while remaining:
                        chunk = source.read(min(1024 * 1024, remaining))
                        if not chunk:
                            raise PolicyError("invalid_archive")
                        stable.write(chunk)
                        remaining -= len(chunk)
                    stable.seek(0)
                    digest = self.validate_archive(stable, reference, digest)
                    stable.seek(0)
                    self.engine.load_image(stable)
        except (OSError, tarfile.TarError, KeyError, ValueError) as exc:
            raise PolicyError("invalid_archive") from exc
        self.verify_image(reference, digest)
        if reference != destination:
            repository, tag = destination.rsplit(":", 1)
            self.engine.request("POST", f"/{self.engine.api_version}/images/{quote(digest, safe='')}/tag",
                                query={"repo": repository, "tag": tag}, expected={201})
            self.verify_image(destination, digest)
        return {"image": destination, "digest": digest}

    @staticmethod
    def validate_archive(source, reference, digest=None):
        """Check safe tar structure and single-image metadata without extracting.

        Accept Docker-save (including legacy sidecars) and OCI-layout archives.
        Docker remains authoritative for image semantics after loading; inspected
        content identity must match before the runtime tag is assigned.
        """
        _preflight_tar(source)
        with tarfile.open(fileobj=source, mode="r:") as archive:
            members = {}
            for member in archive:
                name = member.name.rstrip("/") if member.isdir() else member.name
                if (len(members) >= 10000 or name in members or
                        not (member.isfile() or member.isdir()) or name.startswith("/") or
                        any(part in ("", ".", "..") for part in name.split("/")) or
                        "\\" in name or any(ord(char) < 32 for char in name)):
                    raise PolicyError("invalid_archive")
                members[name] = member

            def read(name):
                member = members.get(name) if isinstance(name, str) else None
                if member is None or not member.isfile() or member.size > MAX_BODY_SIZE:
                    raise PolicyError("invalid_archive")
                return archive.extractfile(member).read(MAX_BODY_SIZE + 1)

            def check_load_reference(value):
                candidate = validate_image_reference(value)
                if canonical_image_reference(candidate) != canonical_image_reference(reference):
                    raise PolicyError("invalid_archive")

            def check_annotations(value):
                pending = [value]
                while pending:
                    node = pending.pop()
                    if isinstance(node, dict):
                        if "annotations" in node:
                            annotations = node["annotations"]
                            if not isinstance(annotations, dict):
                                raise PolicyError("invalid_archive")
                            for key in ("org.opencontainers.image.ref.name", "io.containerd.image.name"):
                                if key in annotations:
                                    check_load_reference(annotations[key])
                        pending.extend(node.values())
                    elif isinstance(node, list):
                        pending.extend(node)

            def check_config(raw):
                nonlocal digest
                actual_digest = "sha256:" + hashlib.sha256(raw).hexdigest()
                if digest is not None and actual_digest != digest:
                    raise PolicyError("invalid_archive")
                digest = actual_digest
                config = _json(raw)
                if not isinstance(config, dict) or config.get("os") != "linux" or not isinstance(config.get("config"), dict) or config["config"].get("Volumes"):
                    raise PolicyError("invalid_archive")

            recognized = False
            if "manifest.json" in members:
                recognized = True
                manifest = _json(read("manifest.json"))
                if not isinstance(manifest, list) or len(manifest) != 1:
                    raise PolicyError("invalid_archive")
                item = strict_fields(manifest[0], {"Config", "RepoTags", "Layers"}, {"LayerSources"})
                if not isinstance(item["RepoTags"], list) or len(item["RepoTags"]) != 1 or not isinstance(item["Layers"], list):
                    raise PolicyError("invalid_archive")
                check_load_reference(item["RepoTags"][0])
                check_annotations(manifest)
                check_config(read(item["Config"]))
                if any(not isinstance(layer, str) or layer not in members or not members[layer].isfile() for layer in item["Layers"]):
                    raise PolicyError("invalid_archive")
            if "repositories" in members:
                repositories = _json(read("repositories"))
                if not isinstance(repositories, dict) or len(repositories) != 1:
                    raise PolicyError("invalid_archive")
                for repository, tags in repositories.items():
                    if not isinstance(tags, dict) or len(tags) != 1:
                        raise PolicyError("invalid_archive")
                    for tag in tags:
                        check_load_reference(repository + ":" + tag)
            if "oci-layout" in members or "index.json" in members:
                recognized = True
                layout = _json(read("oci-layout"))
                index = _json(read("index.json"))
                if not isinstance(layout, dict) or layout.get("imageLayoutVersion") != "1.0.0" or not isinstance(index, dict):
                    raise PolicyError("invalid_archive")
                check_annotations(index)
                manifests = index.get("manifests")
                if not isinstance(manifests, list) or len(manifests) != 1:
                    raise PolicyError("invalid_archive")

                def blob(descriptor):
                    if not isinstance(descriptor, dict):
                        raise PolicyError("invalid_archive")
                    blob_digest = validate_digest(descriptor.get("digest"))
                    raw = read("blobs/sha256/" + blob_digest[7:])
                    if descriptor.get("size") != len(raw) or hashlib.sha256(raw).hexdigest() != blob_digest[7:]:
                        raise PolicyError("invalid_archive")
                    return raw

                manifest = _json(blob(manifests[0]))
                if not isinstance(manifest, dict) or not isinstance(manifest.get("layers"), list):
                    raise PolicyError("invalid_archive")
                check_annotations(manifest)
                check_config(blob(manifest.get("config")))
                for layer in manifest["layers"]:
                    if not isinstance(layer, dict):
                        raise PolicyError("invalid_archive")
                    layer_digest = validate_digest(layer.get("digest"))
                    member = members.get("blobs/sha256/" + layer_digest[7:])
                    if member is None or not member.isfile() or member.size != layer.get("size"):
                        raise PolicyError("invalid_archive")
            if not recognized or digest is None:
                raise PolicyError("invalid_archive")
            return digest


def create_app(policy: RuntimePolicy, engine: DockerEngine, secret: bytes) -> RuntimeAgent:
    return RuntimeAgent(policy, engine, secret)


def app_from_environment():
    try:
        policy = RuntimePolicy(os.environ["MICROCAPSULE_INSTANCE_ID"],
                               Path(os.environ["MICROCAPSULE_APPS_ROOT"]),
                               os.environ["MICROCAPSULE_NETWORK_NAME"],
                               os.environ["MICROCAPSULE_RUNNER_IMAGE"])
        secret = Path(os.environ["MICROCAPSULE_AGENT_SECRET_FILE"]).read_bytes()
        return create_app(policy, DockerEngine(os.environ.get("MICROCAPSULE_DOCKER_SOCKET", "/var/run/docker.sock")), secret)
    except (KeyError, OSError, ValueError):
        raise RuntimeError("invalid agent configuration") from None


class _EnvironmentApp:
    def __init__(self):
        self.app = None

    async def __call__(self, scope, receive, send):
        if self.app is None:
            self.app = app_from_environment()
        await self.app(scope, receive, send)


runtime_agent = _EnvironmentApp()


@contextmanager
def bind_socket(uds=DEFAULT_SOCKET):
    path = Path(uds)
    if not path.is_absolute() or "://" in str(uds) or path.parent.resolve() != path.parent:
        raise ValueError("Unix socket path required")
    path.parent.mkdir(mode=0o750, parents=True, exist_ok=True)
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    identity = None
    try:
        old_mask = os.umask(0o117)
        try:
            sock.bind(str(path))  # Never remove an existing file or live socket.
        finally:
            os.umask(old_mask)
        info = path.stat()
        identity = (info.st_dev, info.st_ino)
        os.chmod(path, 0o660)
        sock.listen(128)
        sock.setblocking(False)
        yield sock
    finally:
        sock.close()
        if identity is not None:
            try:
                info = path.lstat()
                if identity == (info.st_dev, info.st_ino):
                    path.unlink()
            except FileNotFoundError:
                pass


def serve(app=None, *, uds=DEFAULT_SOCKET, host=None, port=None):
    if host is not None or port is not None or not isinstance(uds, str) or not uds.startswith("/") or "://" in uds:
        raise ValueError("Unix socket startup required")
    import uvicorn
    app = app if app is not None else app_from_environment()
    with bind_socket(uds) as sock:
        config = uvicorn.Config(app, uds=uds, workers=1, access_log=False, server_header=False,
                                limit_concurrency=64)
        uvicorn.Server(config).run(sockets=[sock])


def main():
    parser = argparse.ArgumentParser(description="MicroCapsule Unix runtime agent")
    parser.add_argument("--uds", default=DEFAULT_SOCKET)
    args = parser.parse_args()
    serve(uds=args.uds)


if __name__ == "__main__":
    main()
