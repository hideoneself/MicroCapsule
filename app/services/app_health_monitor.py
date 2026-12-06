"""Local HTTP probes and transition state for running microapp services."""

from datetime import datetime, timezone
import re
import socket
from threading import Lock
from time import monotonic

HEALTH_EVENTS = {
    "failed": "微应用健康检查连续失败",
    "recovered": "微应用健康检查已恢复",
    "restart_success": "健康检查异常触发自动重启，启动成功",
    "restart_failure": "健康检查异常触发自动重启，启动失败",
}


def probe_health(port: int, path: str, timeout: float = 0.75) -> bool:
    if not 0 < port <= 65535 or not path.startswith("/") or path.startswith("//"):
        return False
    if any(ord(char) <= 32 or ord(char) >= 127 for char in path):
        return False
    deadline = monotonic() + timeout
    request = f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\n\r\n"
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout) as connection:
            connection.settimeout(max(0.001, deadline - monotonic()))
            connection.sendall(request.encode("ascii"))
            response = b""
            while len(response) < 256 and b"\r\n" not in response:
                remaining = deadline - monotonic()
                if remaining <= 0:
                    return False
                connection.settimeout(remaining)
                chunk = connection.recv(256 - len(response))
                if not chunk:
                    return False
                response += chunk
        status, separator, _ = response.partition(b"\r\n")
        return bool(separator and re.fullmatch(rb"HTTP/1\.[01] 2[0-9]{2}(?: [^\r\n]*)?", status))
    except OSError:
        return False


class HealthMonitor:
    def __init__(self):
        self._states = {}
        self._lock = Lock()

    @staticmethod
    def configured(app):
        return app.runtime_type == "python" and app.execution_mode == "service" and bool(app.health_path)

    @staticmethod
    def _identity(app):
        return app.id, app.pid, app.port, app.health_path

    def retain(self, app_ids):
        with self._lock:
            self._states = {key: value for key, value in self._states.items() if key in app_ids}

    def _sample(self, app):
        sample = self._states.get(app.app_id)
        return sample if sample and sample[0] == self._identity(app) else None

    def status(self, app):
        if not self.configured(app):
            return None
        if app.status != "running":
            return {"state": "paused"}
        with self._lock:
            sample = self._sample(app)
        if sample is None:
            return {"state": "pending"}
        _, failures, alerted, checked_at = sample
        state = "unhealthy" if alerted else "checking" if failures else "healthy"
        return {"state": state, "checked_at": checked_at}

    def follow_restart(self, app):
        """Carry a health incident across an automatic process replacement."""
        with self._lock:
            sample = self._states.get(app.app_id)
            if sample and sample[0][0] == app.id and sample[2]:
                self._states[app.app_id] = self._identity(app), 0, True, sample[3]

    def record(self, app, healthy, save_event):
        with self._lock:
            sample = self._sample(app)
            _, failures, alerted, _ = sample or (None, 0, False, None)
            failures = 0 if healthy else min(failures + 1, 3)
            if healthy and alerted:
                save_event("recovered")
            elif failures == 3 and not alerted:
                save_event("failed")
            self._states[app.app_id] = (
                self._identity(app), failures, not healthy and (alerted or failures == 3),
                datetime.now(timezone.utc).isoformat(),
            )
            return failures == 3


app_health_monitor = HealthMonitor()
