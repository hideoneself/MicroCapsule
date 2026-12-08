"""Local RPC for the rootless Podman worker."""

from dataclasses import asdict
import json
import os
from pathlib import Path
import re
import socket
import socketserver
import struct

from app.services.container_runtime import ContainerRuntimeError, ContainerStatus, PodmanRuntime

_LIMIT = 4096
_REPLY_LIMIT = 1024 * 1024
_OPERATIONS = {"start", "stop", "remove", "status", "logs"}


class PodmanBridge:
    def __init__(self, path):
        self.path = path

    def _call(self, operation, app, **options):
        request = {"operation": operation, "app_id": app.app_id, **options}
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
                connection.settimeout(155)
                connection.connect(self.path)
                connection.sendall(json.dumps(request).encode() + b"\n")
                with connection.makefile("rb") as stream:
                    line = stream.readline(_REPLY_LIMIT + 1)
            if not line.endswith(b"\n") or len(line) > _REPLY_LIMIT:
                raise ValueError("invalid reply length")
            reply = json.loads(line)
        except (OSError, ValueError) as error:
            raise ContainerRuntimeError("OCI worker unavailable") from error
        if "error" in reply:
            raise ContainerRuntimeError(reply["error"])
        return reply["result"]

    def start(self, app, port):
        return self._call("start", app, port=port)

    def status(self, app):
        return ContainerStatus(**self._call("status", app))

    def stop(self, app):
        self._call("stop", app)

    def remove(self, app):
        self._call("remove", app)

    def logs(self, app, limit, include_history=False):
        return self._call("logs", app, limit=limit, include_history=include_history)


def _dispatch(request, db, runtime, apps_root):
    from app.models.app import MicroApp

    operation, app_id = request.get("operation"), request.get("app_id")
    if not isinstance(operation, str) or operation not in _OPERATIONS:
        raise ContainerRuntimeError("Unsupported OCI operation")
    if not isinstance(app_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", app_id):
        raise ContainerRuntimeError("Invalid application ID")
    fields = {"start": {"port"}, "logs": {"limit", "include_history"}}.get(operation, set())
    if set(request) != {"operation", "app_id"} | fields:
        raise ContainerRuntimeError("Invalid OCI request")
    app = db.query(MicroApp).filter_by(app_id=app_id, runtime_type="oci").one_or_none()
    if app is None:
        raise ContainerRuntimeError("OCI application does not exist")
    if operation == "start":
        port = request["port"]
        if type(port) is not int or not 1024 <= port <= 65535 or app.port != port:
            raise ContainerRuntimeError("OCI port is not allocated to this application")
        folder = apps_root / app_id
        archive = folder / "image.tar"
        if folder.is_symlink() or archive.is_symlink() or not archive.is_file():
            raise ContainerRuntimeError("OCI image archive is missing or invalid")
        runtime.import_image(str(archive), app.image_ref)
        return runtime.start(app, port)
    if operation == "status":
        return asdict(runtime.status(app))
    if operation == "logs":
        return runtime.logs(app, request["limit"], request["include_history"] is True)[-100000:]
    return getattr(runtime, operation)(app)


def serve(path):
    import logging
    import subprocess

    from app.config import settings
    from app.database import SessionLocal

    def run(argv, **kwargs):
        return subprocess.run([argv[0], "--cgroup-manager=cgroupfs", *argv[1:]], **kwargs)

    runtime = PodmanRuntime(settings.container_binary, runner=run)
    root = Path(settings.apps_dir).resolve()
    logger = logging.getLogger(__name__)

    class Handler(socketserver.StreamRequestHandler):
        timeout = 4

        def handle(self):
            pid, uid, gid = struct.unpack("3i", self.request.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
            if uid != os.getuid():
                return
            try:
                line = self.rfile.readline(_LIMIT + 1)
                if not line.endswith(b"\n") or len(line) > _LIMIT:
                    return
                request = json.loads(line)
                if not isinstance(request, dict):
                    return
                with SessionLocal() as db:
                    reply = {"result": _dispatch(request, db, runtime, root)}
            except ContainerRuntimeError as error:
                logger.warning("OCI operation failed: %s", error)
                reply = {"error": "OCI worker rejected the operation"}
            except (ValueError, OSError):
                reply = {"error": "Invalid OCI request"}
            try:
                self.wfile.write(json.dumps(reply, ensure_ascii=False).encode() + b"\n")
            except OSError:
                pass

    Path(path).unlink(missing_ok=True)
    with socketserver.UnixStreamServer(path, Handler) as server:
        os.chmod(path, 0o600)
        server.serve_forever()


if __name__ == "__main__":
    import sys
    serve(sys.argv[1])
