"""Narrow, defensive Podman CLI adapter for OCI microapplications.

The adapter deliberately exposes only the lifecycle operations the platform
needs.  It never accepts caller-supplied Podman flags, does not build or pull
images, and publishes container ports on loopback only.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import os
import re
import subprocess
from typing import Callable, Sequence


class ContainerRuntimeError(RuntimeError):
    """Raised when the local Podman runtime cannot safely complete an action."""


@dataclass(frozen=True)
class ContainerStatus:
    exists: bool
    running: bool
    healthy: bool | None
    container_id: str
    host_port: int


_APP_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_IMAGE_REF_RE = re.compile(
    r"^(?:(?:localhost|[a-z0-9](?:[a-z0-9-]*[a-z0-9])?"
    r"(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+)(?::[0-9]{1,5})?/)?"
    r"[a-z0-9]+(?:[._-][a-z0-9]+)*(?:/[a-z0-9]+(?:[._-][a-z0-9]+)*)*"
    r"(?::[A-Za-z0-9_][A-Za-z0-9_.-]{0,127})?"
    r"(?:@sha256:[a-f0-9]{64})?$"
)
_MAX_LOG_LINES = 1000
_DEFAULT_TIMEOUT_SECONDS = 30
_STDERR_LIMIT = 1000
_MANAGED_LABEL = "io.microcapsule.managed"
_APP_ID_LABEL = "io.microcapsule.app-id"


class PodmanRuntime:
    """Execute a fixed, safe subset of Podman commands.

    ``runner`` is injected for tests; production uses :func:`subprocess.run`.
    Every invocation stays an argument list with ``shell=False``.
    """

    def __init__(
        self,
        binary: str | None = None,
        runner: Callable = subprocess.run,
    ) -> None:
        selected_binary = binary or "/usr/bin/podman"
        if not isinstance(selected_binary, str) or not selected_binary.strip():
            raise ContainerRuntimeError("Podman binary path is invalid")
        self.binary = selected_binary
        self._runner = runner

    def _run(self, args: Sequence[str], timeout: int = _DEFAULT_TIMEOUT_SECONDS):
        """Run one preconstructed Podman command and normalize process errors."""
        try:
            completed = self._runner(
                [self.binary, *args],
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
                shell=False,
            )
        except FileNotFoundError as exc:
            raise ContainerRuntimeError("Podman binary is unavailable") from exc
        except subprocess.TimeoutExpired as exc:
            raise ContainerRuntimeError("Podman command timed out") from exc
        except OSError as exc:
            raise ContainerRuntimeError("Podman command could not be started") from exc

        if getattr(completed, "returncode", 1) != 0:
            stderr = str(getattr(completed, "stderr", "") or "")[-_STDERR_LIMIT:]
            detail = stderr.strip() or "Podman command failed"
            raise ContainerRuntimeError(f"Podman command failed: {detail}")
        return completed

    def available(self) -> bool:
        """Return whether Podman can answer a harmless local version query."""
        try:
            self._run(["version", "--format", "{{.Client.Version}}"], timeout=5)
        except ContainerRuntimeError:
            return False
        return True

    @staticmethod
    def _text(value: object, field: str) -> str:
        if not isinstance(value, str) or not value or "\x00" in value:
            raise ContainerRuntimeError(f"{field} is invalid")
        return value

    @staticmethod
    def _port(value: object, field: str) -> int:
        if isinstance(value, bool):
            raise ContainerRuntimeError(f"{field} is invalid")
        try:
            port = int(value)
        except (TypeError, ValueError) as exc:
            raise ContainerRuntimeError(f"{field} is invalid") from exc
        if not 1 <= port <= 65535:
            raise ContainerRuntimeError(f"{field} is invalid")
        return port

    def _app_id(self, app: object) -> str:
        app_id = self._text(getattr(app, "app_id", None), "app ID")
        if _APP_ID_RE.fullmatch(app_id) is None:
            raise ContainerRuntimeError("app ID is invalid")
        return app_id

    def _image_reference(self, value: object) -> str:
        image_ref = self._text(value, "image reference")
        if _IMAGE_REF_RE.fullmatch(image_ref) is None:
            raise ContainerRuntimeError("image reference is invalid")
        return image_ref

    def _container_target(self, app: object) -> str:
        """Return the only container name this runtime is permitted to address."""
        return f"mc-{self._app_id(app)}"

    @staticmethod
    def _json_object(stdout: object, purpose: str) -> dict:
        try:
            data = json.loads(str(stdout or ""))
        except (TypeError, ValueError) as exc:
            raise ContainerRuntimeError(f"Podman returned invalid {purpose} JSON") from exc
        if isinstance(data, list):
            if len(data) != 1:
                raise ContainerRuntimeError(f"Podman returned invalid {purpose} JSON")
            data = data[0]
        if not isinstance(data, dict):
            raise ContainerRuntimeError(f"Podman returned invalid {purpose} JSON")
        return data

    def _inspect_container(self, target: str) -> dict:
        result = self._run(["container", "inspect", target])
        return self._json_object(result.stdout, "container inspect")

    def _require_managed_container(self, app: object) -> str:
        app_id = self._app_id(app)
        target = self._container_target(app)
        inspected = self._inspect_container(target)
        expected_name = f"mc-{app_id}"
        if inspected.get("Name") not in (expected_name, f"/{expected_name}"):
            raise ContainerRuntimeError("container name does not match this application")
        config = inspected.get("Config")
        labels = config.get("Labels") if isinstance(config, dict) else None
        if not isinstance(labels, dict):
            raise ContainerRuntimeError("container management labels are missing")
        if labels.get(_MANAGED_LABEL) != "true" or labels.get(_APP_ID_LABEL) != app_id:
            raise ContainerRuntimeError("container is not managed by this application")
        return target

    def import_image(self, archive_path: str, expected_ref: str) -> None:
        """Load an already-uploaded OCI archive and verify its requested image.

        The second inspect is the source of truth; Podman's human-readable
        ``load`` output is intentionally never parsed.
        """
        archive = os.fspath(archive_path)
        archive = self._text(archive, "image archive path")
        expected = self._image_reference(expected_ref)
        self._run(["load", "--input", archive])
        result = self._run(["image", "inspect", expected, "--format", "{{json .}}"])
        image = self._json_object(result.stdout, "image inspect")
        references = []
        for key in ("RepoTags", "RepoDigests"):
            values = image.get(key)
            if isinstance(values, list):
                references.extend(value for value in values if isinstance(value, str))
        if expected not in references:
            raise ContainerRuntimeError("loaded image does not match expected reference")

    def start(self, app: object, host_port: int) -> str:
        """Start one labeled, constrained container using fixed CLI options."""
        app_id = self._app_id(app)
        image_ref = self._image_reference(getattr(app, "image_ref", None))
        container_port = self._port(getattr(app, "container_port", None), "container port")
        published_port = self._port(host_port, "host port")

        max_memory = getattr(app, "max_memory_mb", 2048)
        if isinstance(max_memory, bool):
            raise ContainerRuntimeError("container memory limit is invalid")
        try:
            max_memory = int(max_memory)
        except (TypeError, ValueError) as exc:
            raise ContainerRuntimeError("container memory limit is invalid") from exc
        if max_memory < 64:
            raise ContainerRuntimeError("container memory limit is invalid")

        max_cpu = getattr(app, "max_cpu", 1.0)
        if isinstance(max_cpu, bool):
            raise ContainerRuntimeError("container CPU limit is invalid")
        try:
            max_cpu = float(max_cpu)
        except (TypeError, ValueError) as exc:
            raise ContainerRuntimeError("container CPU limit is invalid") from exc
        if not 0.1 <= max_cpu <= 64:
            raise ContainerRuntimeError("container CPU limit is invalid")

        args = [
            "run",
            "--detach",
            "--pull=never",
            "--name", f"mc-{app_id}",
            "--label", f"{_MANAGED_LABEL}=true",
            "--label", f"{_APP_ID_LABEL}={app_id}",
            "--cap-drop=all",
            "--security-opt=no-new-privileges",
            "--read-only",
            f"--memory={max_memory}m",
            f"--cpus={max_cpu:g}",
            "--pids-limit=256",
            "--env", "APP_HOST=0.0.0.0",
            "--env", f"APP_PORT={container_port}",
            "--publish", f"127.0.0.1:{published_port}:{container_port}",
        ]
        args.append(image_ref)
        container_id = str(self._run(args).stdout or "").strip()
        if not container_id:
            raise ContainerRuntimeError("Podman did not return a container ID")
        return container_id

    def stop(self, app: object) -> None:
        """Stop a container only after proving platform ownership through labels."""
        self._run(["stop", "--time", "10", self._require_managed_container(app)])

    def remove(self, app: object) -> None:
        """Remove a container only after proving platform ownership through labels."""
        self._run(["rm", "--force", self._require_managed_container(app)])

    def status(self, app: object) -> ContainerStatus:
        """Return parsed container state without starting, pulling, or changing it."""
        target = getattr(app, "container_id", "")
        if not target:
            return ContainerStatus(False, False, None, "", 0)
        target = self._container_target(app)
        inspected = self._inspect_container(target)
        state = inspected.get("State")
        if not isinstance(state, dict):
            raise ContainerRuntimeError("Podman returned invalid container state")
        running = state.get("Running") is True
        health = state.get("Health")
        health_status = health.get("Status") if isinstance(health, dict) else None
        healthy = {"healthy": True, "unhealthy": False}.get(health_status)
        return ContainerStatus(
            exists=True,
            running=running,
            healthy=healthy,
            container_id=str(inspected.get("Id") or target),
            host_port=self._host_port(inspected, app),
        )

    def _host_port(self, inspected: dict, app: object) -> int:
        container_port = self._port(getattr(app, "container_port", None), "container port")
        network = inspected.get("NetworkSettings")
        ports = network.get("Ports") if isinstance(network, dict) else None
        bindings = ports.get(f"{container_port}/tcp") if isinstance(ports, dict) else None
        if not isinstance(bindings, list):
            return 0
        for binding in bindings:
            if not isinstance(binding, dict) or binding.get("HostIp") != "127.0.0.1":
                continue
            try:
                return self._port(binding.get("HostPort"), "host port")
            except ContainerRuntimeError:
                continue
        return 0

    def logs(self, app: object, limit: int, include_history: bool = False) -> str:
        """Return a bounded number of recent log lines from the known container."""
        try:
            limit = int(limit)
        except (TypeError, ValueError) as exc:
            raise ContainerRuntimeError("log limit is invalid") from exc
        limit = min(max(limit, 1), _MAX_LOG_LINES)
        args = ["logs", "--tail", str(limit)]
        if not include_history:
            from app.log_utils import local_day_utc_bounds
            start, end = local_day_utc_bounds()
            args += ["--since", start.isoformat(), "--until", end.isoformat()]
        return str(
            self._run(args + [self._container_target(app)]).stdout
            or ""
        )


def docker_oci_runtime(app, db=None):
    """Dispatch OCI only when Docker mode is explicitly enabled."""
    from app.config import settings
    if settings.docker_enabled and getattr(app, 'runtime_type', None) == 'oci':
        from app.services.docker_oci_runtime import DockerOCIRuntime
        return DockerOCIRuntime(db)
    return None
