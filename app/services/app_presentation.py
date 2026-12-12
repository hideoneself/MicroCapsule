"""Public runtime projection: explicit fields, stable codes, short identities."""
import re

from app.config import settings
from app.services.app_audit import audit_app

# Never reflect free-form Docker/Podman/transport/database exception text.
_PUBLIC_ERRORS = frozenset({
    '启动超时',  # Existing fixed user-facing label, never arbitrary diagnostics.
    'runtime_unavailable', 'runtime_not_found', 'runtime_not_ready',
    'runtime_already_running', 'runtime_persistence_failed', 'runtime_install_failed',
    'platform_stopping', 'preparation_failed', 'ownership_conflict',
    'container_identity_conflict', 'container_configuration_conflict',
    'image_policy_conflict', 'network_policy_conflict', 'invalid_request',
    'invalid_archive', 'invalid_configuration', 'invalid_response', 'agent_error',
})
_UNAVAILABLE = frozenset({'runtime_unavailable', 'invalid_configuration', 'agent_error',
                           'invalid_response', 'platform_stopping'})
_PUBLIC_APP_FIELDS = ('id', 'app_id', 'name', 'version', 'description', 'owner_id',
                      'created_at', 'updated_at', 'web_ui', 'report_enabled')
_MANAGED_APP_FIELDS = ('max_memory_mb', 'max_cpu_time_s', 'execution_mode',
                       'runtime_type', 'port', 'max_cpu', 'container_port',
                       'network_mode', 'health_path', 'restart_limit', 'restart_count',
                       'max_disk_mb', 'pid')


def public_runtime_error(error, fallback='runtime_operation_failed'):
    value = str(error)
    return value if value in _PUBLIC_ERRORS else fallback


def runtime_error_status(error):
    return 503 if public_runtime_error(error) in _UNAVAILABLE else 500


def runtime_backend(app):
    if settings.docker_enabled:
        return 'docker'
    return 'podman' if app.runtime_type == 'oci' else 'native'


def runtime_view(app, managed, *, state=None, unavailable=False):
    """Availability is public; runtime/lifecycle details require management."""
    state = state or {}
    status = state.get('status', app.status)
    if status not in {'running', 'stopped', 'stopping', 'error'}:
        status = 'error'
    healthy = state.get('healthy')
    available = not unavailable and status == 'running' and healthy is not False
    result = {'status': status if managed else ('running' if available else 'stopped'),
              'availability': 'available' if available else 'unavailable'}
    if not managed:
        return result
    backend = runtime_backend(app)
    identity = state.get('container_id', app.container_id) or ''
    # An unexpected value never becomes a public identifier or HTML fragment.
    summary = identity[:12] if isinstance(identity, str) and re.fullmatch('[a-f0-9]{64}', identity) else ''
    if unavailable:
        health = 'unavailable'
    elif backend == 'native':
        health = 'not_applicable'
    elif status in {'stopped', 'stopping'}:
        health = 'stopped'
    elif healthy is True:
        health = 'healthy'
    elif healthy is False:
        health = 'unhealthy'
    else:
        health = 'unknown'
    result.update(runtime_backend=backend, runtime_id_summary=summary,
                  container_health=health)
    return result


def describe_app(app, managed, administer, *, state=None, unavailable=False):
    raw = app.to_dict()
    result = {key: raw[key] for key in _PUBLIC_APP_FIELDS}
    if managed:
        result.update({key: raw[key] for key in _MANAGED_APP_FIELDS})
        result['last_error'] = public_runtime_error(app.last_error) if app.last_error else ''
    result.update(runtime_view(app, managed, state=state, unavailable=unavailable),
                  can_manage=managed, can_administer=administer)
    return result
