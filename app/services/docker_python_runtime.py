"""Python lifecycle through the restricted runtime agent, without host ports."""
from __future__ import annotations

from sqlalchemy import update

from app.config import settings
from app.database import utcnow
from app.models.app import MicroApp
from functools import wraps
from app.services.operations import STOPPING, app_operation_lock
from app.services.runtime_agent_client import RuntimeAgentClient, RuntimeAgentError
from app.services.sandbox import MicroAppSandbox, SandboxError


def uses_docker_python(app):
    return settings.docker_enabled and getattr(app, 'runtime_type', None) == 'python'


def _serialized(function):
    @wraps(function)
    def wrapped(self, app, *args, **kwargs):
        with app_operation_lock(app.app_id):
            return function(self, app, *args, **kwargs)
    return wrapped


class DockerPythonRuntime:
    def __init__(self, db=None):
        self.db = db

    def _client(self):
        try:
            return RuntimeAgentClient(settings.docker_agent_socket, settings.docker_agent_secret)
        except RuntimeAgentError as error:
            raise SandboxError(error.code) from None

    def _options(self, app):
        # The agent currently permits only its configured internal network.
        if getattr(app, 'network_mode', 'shared') not in (None, 'shared'):
            raise SandboxError('invalid_request')
        return {'runtime': 'python',
                'memory': (app.max_memory_mb or settings.default_max_memory_mb) * 1048576,
                'nano_cpus': int(settings.sandbox_cpu_quota * 1000000000),
                'pids': settings.sandbox_pids_limit}

    def _status(self, client, app):
        state = client.status(app)
        if state.error:
            raise SandboxError(state.error)
        if state.target is not None and state.target.port != 5000:
            raise SandboxError('invalid_response')
        return state

    def _commit(self):
        if self.db is not None:
            try:
                self.db.commit()
            except Exception:
                try:
                    self.db.rollback()
                except Exception:
                    pass
                raise SandboxError('runtime_persistence_failed') from None

    def _persist(self, app, *, status, target=None, container_id='', resume=0):
        app.status = status
        app.container_id = target.container_id if target else container_id
        app.runtime_host = target.host if target else ''
        app.container_port = target.port if target else 0
        app.port = target.port if target else 0
        app.pid = -1
        app.resume_on_start = resume
        app.updated_at = utcnow()
        self._commit()

    def _cleanup_started(self, client, app_id, container_id):
        """Cleanup must remain independent of ORM expiry or database access."""
        try:
            client.stop(app_id, expected_container_id=container_id)
        except RuntimeAgentError as error:
            if error.code == 'runtime_not_found':
                return True
            if error.code == 'container_identity_conflict':
                return False
        except Exception:
            return False
        try:
            client.remove(app_id, expected_container_id=container_id)
            return True
        except RuntimeAgentError as error:
            return error.code == 'runtime_not_found'
        except Exception:
            return False

    def _record_start_failure(self, app, app_id, container_id, removed, resume_intent):
        # A separate best-effort UPDATE can clear stale state if storage returns.
        # Core DML avoids loading any expired ORM attribute after rollback.
        values = dict(status='stopped' if removed else 'error',
                      container_id='' if removed else container_id,
                      runtime_host='', container_port=0, port=0, pid=-1,
                      resume_on_start=resume_intent, updated_at=utcnow())
        try:
            if self.db is None:
                for key, value in values.items():
                    setattr(app, key, value)
            else:
                with self.db.no_autoflush:
                    self.db.execute(update(MicroApp.__table__).where(
                        MicroApp.__table__.c.app_id == app_id).values(**values))
                self._commit()
        except Exception:
            if self.db is not None:
                try:
                    self.db.rollback()
                except Exception:
                    pass

    @_serialized
    def prepare(self, app):
        try:
            self._client().prepare(app, self._options(app))
        except RuntimeAgentError as error:
            raise SandboxError(error.code) from None

    @_serialized
    def start(self, app):
        from app.services.app_lifecycle import RuntimeStartResult
        if STOPPING.is_set():
            raise SandboxError('platform_stopping')
        client = self._client()
        resume_intent = int(app.resume_on_start or 0)
        options = self._options(app)
        # Validate identity before touching any application-controlled path.
        try:
            app_id = client._app_id(app)
            client._options(dict(options, internal_port=5000))
        except RuntimeAgentError as error:
            raise SandboxError(error.code) from None
        MicroAppSandbox(app, self.db).write_runtime_config()
        state = self._status(client, app)
        if state.exists and state.running:
            raise SandboxError('runtime_already_running')
        try:
            if state.exists:
                previous_id = app.container_id or state.target.container_id
                client.remove(app_id, expected_container_id=previous_id)
            target = client.start(app_id, dict(options, internal_port=5000))
        except RuntimeAgentError as error:
            raise SandboxError(error.code) from None
        container_id = target.container_id
        try:
            state = self._status(client, app_id)
            if (not state.exists or not state.running or state.healthy is False
                    or state.target != target or target.port != 5000):
                raise SandboxError('runtime_not_ready')
            self._persist(app, status='running', target=target)
        except SandboxError:
            removed = self._cleanup_started(client, app_id, container_id)
            self._record_start_failure(app, app_id, container_id, removed, resume_intent)
            raise
        return RuntimeStartResult(target.container_id, -1, target.port)

    @_serialized
    def stop(self, app, *, preserve_for_restart=False):
        client = self._client()
        app_id = app.app_id
        state = self._status(client, app_id)
        expected_id = app.container_id or (state.target.container_id if state.target else '')
        # Preserve shutdown/manual-stop intent even if the platform exits
        # between the agent mutation and final state persistence.
        app.status = 'stopping'
        app.resume_on_start = int(preserve_for_restart)
        self._commit()
        try:
            if state.exists and state.running:
                client.stop(app_id, expected_container_id=expected_id)
        except RuntimeAgentError as error:
            raise SandboxError(error.code) from None
        self._persist(app, status='stopped',
                      container_id=state.target.container_id if state.target else '',
                      resume=int(preserve_for_restart))

    @_serialized
    def remove(self, app, *, preserve_for_restart=False):
        client = self._client()
        app_id = app.app_id
        state = self._status(client, app_id)
        expected_id = app.container_id or (state.target.container_id if state.target else '')
        try:
            if state.exists:
                if state.running:
                    client.stop(app_id, expected_container_id=expected_id)
                client.remove(app_id, expected_container_id=expected_id)
        except RuntimeAgentError as error:
            raise SandboxError(error.code) from None
        self._persist(app, status='stopped', resume=int(preserve_for_restart))

    @_serialized
    def restart(self, app):
        self.stop(app, preserve_for_restart=True)
        self.remove(app, preserve_for_restart=True)
        app.restart_count = 0
        return self.start(app)

    @_serialized
    def recover(self, app):
        from app.services.app_lifecycle import RuntimeStartResult
        state = self._status(self._client(), app)
        if state.exists and state.running:
            if state.healthy is False:
                raise SandboxError('runtime_not_ready')
            self._persist(app, status='running', target=state.target)
            return RuntimeStartResult(state.target.container_id, -1, state.target.port)
        return self.start(app)

    @_serialized
    def status(self, app):
        state = self._status(self._client(), app)
        status = 'running' if state.running else 'stopped'
        if state.healthy is False and state.running:
            status = 'error'
        target = state.target if state.running and state.healthy is not False else None
        identifier = state.target.container_id if state.target else ''
        self._persist(app, status=status, target=target, container_id=identifier,
                      resume=int(getattr(app, 'resume_on_start', 0) or 0))
        return {'app_id': app.app_id, 'runtime_type': 'python', 'status': status,
                'pid': -1, 'container_id': identifier, 'runtime_id': identifier,
                'runtime_host': target.host if target else '',
                'container_port': target.port if target else 0,
                'port': target.port if target else 0, 'healthy': state.healthy}

    def logs(self, app, limit=100, offset=0, include_history=False):
        try:
            output = self._client().logs(app, max(1, min(int(limit), 1000)), include_history)
        except RuntimeAgentError as error:
            raise SandboxError(error.code) from None
        return [{'log_type': 'stdout', 'message': line, 'created_at': ''}
                for line in output.splitlines() if line]
