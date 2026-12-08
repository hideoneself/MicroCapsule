"""Runtime-aware lifecycle orchestration for Python and OCI microapps."""
from __future__ import annotations

from dataclasses import dataclass
import os
import socket
import threading
import time

from app.config import settings
from app.services.operations import serialized_app
from app.database import utcnow
from app.services.container_runtime import ContainerRuntimeError, PodmanRuntime, docker_oci_runtime
from app.services.sandbox import (
    MicroAppSandbox,
    SandboxError,
    allocate_port,
    run_app_in_sandbox,
)


@dataclass(frozen=True)
class RuntimeStartResult:
    runtime_id: str
    pid: int
    port: int


_oci_port_lock = threading.Lock()


def _runtime_type(app) -> str:
    runtime_type = getattr(app, "runtime_type", None)
    if runtime_type not in ("python", "oci"):
        raise SandboxError(f"unsupported runtime: {runtime_type!r}")
    return runtime_type


def _docker_runtime(app, db=None):
    from app.services.docker_python_runtime import DockerPythonRuntime, uses_docker_python
    return DockerPythonRuntime(db) if uses_docker_python(app) else docker_oci_runtime(app, db)


def prepare_app_runtime(app, db):
    """Prepare installed Python code or import canonical OCI image.tar."""
    docker = _docker_runtime(app, db)
    if docker is not None:
        docker.prepare(app)


def _podman(runtime=None):
    if runtime is not None:
        return runtime
    if not getattr(settings, "containers_enabled", True):
        raise SandboxError("OCI container runtime is disabled")
    worker_socket = os.getenv("MICROCAPSULE_OCI_WORKER_SOCKET")
    if worker_socket:
        from app.services.podman_bridge import PodmanBridge
        return PodmanBridge(worker_socket)
    return PodmanRuntime(binary=getattr(settings, "container_binary", "/usr/bin/podman"))


def _commit(db) -> None:
    if db is not None:
        db.commit()


def _set_oci_state(app, db, *, status, container_id, port) -> None:
    app.status = status
    app.container_id = container_id
    app.pid = -1
    app.port = port
    app.updated_at = utcnow()
    _commit(db)


def _tcp_ready(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.25):
            return True
    except OSError:
        return False


def _wait_for_oci_readiness(app, runtime) -> None:
    timeout = max(0, int(getattr(settings, "container_startup_timeout_s", 30)))
    deadline = time.monotonic() + timeout
    while True:
        state = runtime.status(app)
        if not state.exists or not state.running:
            raise SandboxError("OCI container exited before becoming ready")
        if state.healthy is True:
            return
        if state.healthy is False:
            raise SandboxError("OCI container reported unhealthy")
        if _tcp_ready(app.port):
            return
        if time.monotonic() >= deadline:
            raise SandboxError("OCI container readiness timed out")
        time.sleep(0.1)


def _oci_error(app, db, runtime, error: Exception) -> SandboxError:
    container_id = getattr(app, "container_id", "")
    port = int(getattr(app, "port", 0) or 0)
    removed = not container_id
    if container_id:
        try:
            runtime.remove(app)
            removed = True
        except Exception:
            pass
    try:
        if db is not None:
            db.rollback()
        _set_oci_state(
            app,
            db,
            status="error",
            container_id="" if removed else container_id,
            port=0 if removed else port,
        )
    except Exception:
        pass
    return error if isinstance(error, SandboxError) else SandboxError(str(error))


@serialized_app
def start_app_runtime(app, db, runtime=None) -> RuntimeStartResult:
    """Start an app through its declared runtime and persist its runtime identity."""
    docker = _docker_runtime(app, db)
    if docker is not None:
        return docker.start(app)
    if _runtime_type(app) == "python":
        if app.status == 'running':
            raise SandboxError('应用已在运行中')
        pid = run_app_in_sandbox(app, db)
        app.resume_on_start = 0
        _commit(db)
        return RuntimeStartResult(str(pid), pid, int(app.port or 0))

    podman = _podman(runtime)
    try:
        # A normal OCI stop retains the container for status/log inspection. A
        # subsequent start removes it through Podman's ownership checks first.
        if getattr(app, "container_id", ""):
            podman.remove(app)
            _set_oci_state(app, db, status="stopped", container_id="", port=0)

        with _oci_port_lock:
            port = allocate_port(db, app.app_id)
            app.port = port
            app.updated_at = utcnow()
            _commit(db)

        container_id = podman.start(app, port)
        _set_oci_state(
            app, db, status="running", container_id=container_id, port=port
        )
        _wait_for_oci_readiness(app, podman)
        app.resume_on_start = 0
        _commit(db)
        return RuntimeStartResult(container_id, -1, port)
    except (ContainerRuntimeError, SandboxError, OSError, ValueError) as error:
        raise _oci_error(app, db, podman, error) from error


@serialized_app
def stop_app_runtime(app, db, runtime=None, *, preserve_for_restart=False, preserve_restart_budget=False) -> None:
    """Stop an app without deleting its registered application data."""
    docker = _docker_runtime(app, db)
    if docker is not None:
        return docker.stop(app, preserve_for_restart=preserve_for_restart)
    # Commit before stopping: a crash during shutdown must not lose the intent.
    app.resume_on_start = int(preserve_for_restart)
    _commit(db)
    if _runtime_type(app) == "python":
        sandbox = MicroAppSandbox(app, db)
        if preserve_restart_budget:
            sandbox.stop(preserve_restart_budget=True)
        else:
            sandbox.stop()
        app.port = 0
        app.updated_at = utcnow()
        _commit(db)
        return

    podman = _podman(runtime)
    try:
        if getattr(app, "container_id", ""):
            podman.stop(app)
        _set_oci_state(
            app,
            db,
            status="stopped",
            container_id=getattr(app, "container_id", ""),
            port=0,
        )
    except ContainerRuntimeError as error:
        try:
            app.status = "error"
            app.updated_at = utcnow()
            _commit(db)
        except Exception:
            pass
        raise SandboxError(str(error)) from error


@serialized_app
def restart_app_runtime(app, db, runtime=None) -> RuntimeStartResult:
    """Replace the current runtime instance with a freshly started one."""
    docker = _docker_runtime(app, db)
    if docker is not None:
        return docker.restart(app)
    if _runtime_type(app) == "python":
        stop_app_runtime(app, db)
        app.restart_count = 0
        _commit(db)
        return start_app_runtime(app, db)

    podman = _podman(runtime)
    if getattr(app, "container_id", ""):
        stop_app_runtime(app, db, runtime=podman)
        remove_app_runtime(app, db, runtime=podman)
    return start_app_runtime(app, db, runtime=podman)


def _recover_python_runtime(app, db) -> RuntimeStartResult:
    app.status = "stopped"
    app.pid = -1
    app.port = 0
    app.updated_at = utcnow()
    _commit(db)
    return start_app_runtime(app, db)


def _recover_oci_runtime(app, db, podman) -> RuntimeStartResult:
    try:
        state = podman.status(app)
    except ContainerRuntimeError:
        # A stale container ID is not proof that a container still exists. The
        # following start remains subject to Podman's canonical-name checks.
        _set_oci_state(app, db, status="stopped", container_id="", port=0)
        return start_app_runtime(app, db, runtime=podman)

    ready = state.healthy is True or (
        state.healthy is None and state.host_port > 0 and _tcp_ready(state.host_port)
    )
    if state.exists and state.running and ready:
        _set_oci_state(
            app,
            db,
            status="running",
            container_id=state.container_id,
            port=state.host_port,
        )
        return RuntimeStartResult(state.container_id, -1, state.host_port)

    try:
        if state.exists:
            if state.running:
                podman.stop(app)
            podman.remove(app)
        _set_oci_state(app, db, status="stopped", container_id="", port=0)
    except ContainerRuntimeError as error:
        raise _oci_error(app, db, podman, error) from error
    return start_app_runtime(app, db, runtime=podman)


@serialized_app
def recover_app_runtime(app, db, runtime=None) -> RuntimeStartResult:
    """Restore an app that was persisted as running across platform restart."""
    docker = _docker_runtime(app, db)
    if docker is not None:
        return docker.recover(app)
    if _runtime_type(app) == "python":
        result = _recover_python_runtime(app, db)
    else:
        result = _recover_oci_runtime(app, db, _podman(runtime))
    app.resume_on_start = 0
    _commit(db)
    return result


@serialized_app
def remove_app_runtime(app, db, runtime=None) -> None:
    """Remove runtime-owned resources; the caller remains responsible for the row."""
    docker = _docker_runtime(app, db)
    if docker is not None:
        if _runtime_type(app) == 'oci':
            return docker.remove(app)
        return MicroAppSandbox(app, db).cleanup()
    if _runtime_type(app) == "python":
        MicroAppSandbox(app, db).cleanup()
        return

    podman = _podman(runtime)
    try:
        if getattr(app, "container_id", ""):
            podman.remove(app)
        _set_oci_state(app, db, status="stopped", container_id="", port=0)
    except ContainerRuntimeError as error:
        try:
            app.status = "error"
            app.updated_at = utcnow()
            _commit(db)
        except Exception:
            pass
        raise SandboxError(str(error)) from error


def get_app_runtime_status(app, runtime=None, db=None) -> dict:
    """Return live runtime state rather than trusting the persisted status alone."""
    docker = _docker_runtime(app, db)
    if docker is not None:
        return docker.status(app)
    if _runtime_type(app) == "python":
        return MicroAppSandbox(app, db).get_status()

    try:
        state = _podman(runtime).status(app)
    except ContainerRuntimeError as error:
        raise SandboxError(str(error)) from error

    if state.exists and state.running:
        actual_status = "error" if state.healthy is False else "running"
    else:
        actual_status = "stopped"
    actual_id = state.container_id if state.exists else ""
    actual_port = state.host_port if state.exists and state.running else 0
    if db is not None and (
        app.status != actual_status
        or app.container_id != actual_id
        or app.port != actual_port
        or app.pid != -1
    ):
        _set_oci_state(
            app,
            db,
            status=actual_status,
            container_id=actual_id,
            port=actual_port,
        )
    return {
        "app_id": app.app_id,
        "runtime_type": "oci",
        "status": actual_status,
        "pid": -1,
        "container_id": actual_id,
        "runtime_id": actual_id,
        "port": actual_port,
        "healthy": state.healthy,
    }


def _parse_file_log(line: str) -> dict:
    line = line.rstrip("\n\r")
    log_type = "system"
    message = line
    created_at = ""
    if line.startswith("["):
        ts_end = line.find("]", 1)
        if ts_end > 0:
            created_at = line[1:ts_end]
            rest = line[ts_end + 1:]
            if rest.startswith("[") and "]" in rest:
                type_end = rest.find("]", 1)
                if type_end > 0:
                    log_type = rest[1:type_end].lower()
                    message = rest[type_end + 1:].strip()
                else:
                    message = rest
    return {"log_type": log_type, "message": message, "created_at": created_at}


def get_app_runtime_logs(app, limit, runtime=None, db=None, offset=0, include_history=False) -> list[dict]:
    """Return normalized log entries for either supported runtime."""
    docker = _docker_runtime(app, db)
    if docker is not None:
        return docker.logs(app, limit, offset, include_history)
    limit = max(1, min(int(limit), 5000))
    if _runtime_type(app) == "oci":
        try:
            output = _podman(runtime).logs(app, limit, include_history=include_history)
        except ContainerRuntimeError as error:
            raise SandboxError(str(error)) from error
        return [
            {"log_type": "stdout", "message": line, "created_at": ""}
            for line in output.splitlines()
            if line
        ]

    from app.log_utils import tail_dated_logs

    items = [
        _parse_file_log(line)
        for line in reversed(tail_dated_logs(settings.logs_dir, app.app_id, limit, include_history))
        if line.rstrip("\n\r")
    ]
    if items:
        return items
    return MicroAppSandbox(app, db).get_logs(limit=limit, offset=max(0, int(offset)), include_history=include_history)
