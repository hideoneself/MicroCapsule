"""OCI lifecycle via the agent's verified imports and immutable container IDs."""
from __future__ import annotations

import math
from sqlalchemy import update

from app.config import settings
from app.database import utcnow
from app.models.app import MicroApp
from app.runtime_agent_policy import PolicyError, validate_image_reference
from app.services.docker_python_runtime import DockerPythonRuntime, _serialized
from app.services.operations import STOPPING
from app.services.runtime_agent_client import RuntimeAgentError
from app.services.sandbox import SandboxError


class DockerOCIRuntime(DockerPythonRuntime):
    """Share transaction/conditional-mutation machinery with Docker Python.

    OCI container_port is installed metadata and must survive stop, failure and
    removal. Only port/runtime_host are cleared when no target is routable.
    """

    def _options(self, app):
        options = super()._options(app)
        cpu = app.max_cpu
        if (isinstance(cpu, bool) or not isinstance(cpu, (int, float))
                or not math.isfinite(cpu) or not 0.1 <= cpu <= 4):
            raise SandboxError('invalid_request')
        try:
            validate_image_reference(app.image_ref)
        except PolicyError:
            raise SandboxError('invalid_request') from None
        options.update(runtime='oci', nano_cpus=int(cpu * 1000000000),
                       pids=settings.container_pids_limit,
                       internal_port=app.container_port,
                       image=f'microcapsule/{settings.docker_instance_id}/{app.app_id}:imported',
                       expected_digest=app.image_digest)
        return options

    def _status(self, client, app):
        state = client.status(app)
        if state.error:
            raise SandboxError(state.error)
        if not isinstance(app, str) and state.target:
            if state.target.port != app.container_port:
                raise SandboxError('container_configuration_conflict')
            if ((app.container_id or state.running) and state.target.container_id != app.container_id
                    or app.runtime_host and state.target.host != app.runtime_host):
                raise SandboxError('container_identity_conflict')
        return state

    def _persist(self, app, *, status, target=None, container_id='', resume=0):
        app.status = status
        app.container_id = target.container_id if target else container_id
        app.runtime_host = target.host if target else ''
        app.port = target.port if target else 0
        if target:
            app.container_port = target.port
        app.pid = -1
        app.resume_on_start = resume
        app.updated_at = utcnow()
        self._commit()

    def _record_start_failure(self, app, app_id, container_id, removed, resume_intent):
        # Never access expired ORM attributes after a failed commit. Preserve
        # installed container_port/image_digest by leaving those columns alone.
        values = dict(status='stopped' if removed else 'error',
                      container_id='' if removed else container_id,
                      runtime_host='', port=0, pid=-1,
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
        """Import canonical image.tar once and persist its verified config ID.

        Package installation must call this before a first start; an existing
        stored digest pins re-imports. The agent owns all archive path handling.
        """
        client = self._client()
        state = self._status(client, app)
        if state.exists and state.running:
            raise SandboxError('runtime_already_running')
        try:
            image = client.import_image(app, app.image_ref, app.image_digest or '')
        except RuntimeAgentError as error:
            raise SandboxError(error.code) from None
        app.image_digest = image.digest
        app.updated_at = utcnow()
        self._commit()

    @_serialized
    def start(self, app):
        from app.services.app_lifecycle import RuntimeStartResult
        if STOPPING.is_set():
            raise SandboxError('platform_stopping')
        client = self._client()
        resume_intent = int(app.resume_on_start or 0)
        try:
            app_id = client._app_id(app)
            options = client._options(self._options(app))
        except RuntimeAgentError as error:
            raise SandboxError(error.code) from None
        state = self._status(client, app)
        if state.exists and state.running:
            raise SandboxError('runtime_already_running')
        try:
            if state.exists:
                client.remove(app_id, expected_container_id=app.container_id or state.target.container_id)
            target = client.start(app_id, options)
        except RuntimeAgentError as error:
            raise SandboxError(error.code) from None
        container_id = target.container_id
        try:
            state = self._status(client, app_id)
            if (not state.exists or not state.running or state.healthy is False
                    or state.target != target or target.port != options['internal_port']):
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
        state = self._status(client, app)
        expected_id = app.container_id or (state.target.container_id if state.target else '')
        app.status = 'stopping'
        app.resume_on_start = int(preserve_for_restart)
        self._commit()
        try:
            if state.exists:
                # Also condition a stopped target: it may have been replaced or
                # started after status. Never silently adopt that replacement.
                client.stop(app_id, expected_container_id=expected_id)
        except RuntimeAgentError as error:
            raise SandboxError(error.code) from None
        self._persist(app, status='stopped',
                      container_id=state.target.container_id if state.target else '',
                      resume=int(preserve_for_restart))

    def status(self, app):
        result = super().status(app)
        result['runtime_type'] = 'oci'
        result['container_port'] = app.container_port
        return result
