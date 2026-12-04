"""Bounded app audit events and request-local actor attribution (no payloads)."""
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
import json
import logging
import re

_ACTOR = ContextVar('microcapsule_audit_actor', default=0)  # 0 = system recovery/scheduler
ACTIONS = frozenset({'start', 'stop', 'restart', 'delete', 'runtime_status',
                     'runtime_prepare', 'image_import', 'upload', 'upload_rollback',
                     'app_access_update', 'container_create', 'container_stop',
                     'container_remove', 'runtime_recover', 'runtime_operation'})
RESULTS = frozenset({'success', 'failure', 'denied'})


def audit_app(actor, app_id, action, result):
    actor = actor if type(actor) is int and actor >= 0 else 0
    safe_id = app_id if isinstance(app_id, str) and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}', app_id) else ''
    logging.getLogger('microcapsule.audit').info(json.dumps({
        'actor': actor, 'app': safe_id,
        'action': action if action in ACTIONS else 'runtime_operation',
        'result': result if result in RESULTS else 'failure',
    }, separators=(',', ':'), ensure_ascii=True))


def audit_permission(actor, target_user, app_id, permission, result):
    """Separate fixed schema for grant changes; never accept request payloads."""
    safe_id = app_id if isinstance(app_id, str) and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}', app_id) else ''
    logging.getLogger('microcapsule.audit').info(json.dumps({
        'actor': actor if type(actor) is int and actor >= 0 else 0,
        'target_user': target_user if type(target_user) is int and target_user >= 0 else 0,
        'app': safe_id,
        'permission': permission if permission in ('none', 'access', 'manage') else 'none',
        'result': result if result in RESULTS else 'failure',
    }, separators=(',', ':'), ensure_ascii=True))


@contextmanager
def audit_actor(actor):
    token = _ACTOR.set(actor)
    try:
        yield
    finally:
        _ACTOR.reset(token)


def audit_runtime(action):
    """Record the verified transport mutation before any later ORM commit."""
    def decorate(operation):
        @wraps(operation)
        def wrapped(self, app, *args, **kwargs):
            app_id = app if isinstance(app, str) else getattr(app, 'app_id', '')
            try:
                result = operation(self, app, *args, **kwargs)
            except Exception:
                audit_app(_ACTOR.get(), app_id, action, 'failure')
                raise
            audit_app(_ACTOR.get(), app_id, action, 'success')
            return result
        return wrapped
    return decorate
