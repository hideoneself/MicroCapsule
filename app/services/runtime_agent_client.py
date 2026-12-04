"""Authenticated, bounded Unix HTTP access to the privileged runtime agent."""

from __future__ import annotations

import http.client
import json
import math
import os
import re
import secrets
import socket
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from app.services.app_audit import audit_runtime

from app.runtime_protocol import (MAX_BODY_SIZE, REQUEST_ID_HEADER,
                                  SIGNATURE_HEADER, TIMESTAMP_HEADER, sign_request)


_MAX_RESPONSE_BYTES = 1024 * 1024
_MAX_CHUNK_LINE_BYTES = 65536
_APP_ID = re.compile(r'[a-z0-9][a-z0-9-]{0,63}\Z')
_INSTANCE_ID = re.compile(r'[a-z0-9][a-z0-9-]{0,31}\Z')
_ERRORS = {
    400: {'invalid_request', 'invalid_app_id', 'invalid_app_directory',
          'invalid_configuration', 'invalid_image_identity', 'invalid_container_name',
          'invalid_archive', 'reserved_image_reference'},
    401: {'authentication_failed'},
    403: {'unix_socket_required'},
    404: {'runtime_not_found', 'not_found'},
    405: {'method_not_allowed'},
    409: {'ownership_conflict', 'image_policy_conflict', 'network_policy_conflict',
          'container_configuration_conflict', 'container_identity_conflict', 'preparation_failed'},
    413: {'request_too_large', 'logs_too_large'},
    429: {'authentication_capacity'},
    500: {'agent_error'},
    502: {'runtime_unavailable', 'invalid_log_stream'},
}
_DEFAULT_ERRORS = {400: 'invalid_request', 401: 'authentication_failed',
                   403: 'unix_socket_required',
                   404: 'not_found', 405: 'method_not_allowed',
                   409: 'ownership_conflict', 413: 'request_too_large',
                   429: 'authentication_capacity', 500: 'agent_error'}


class RuntimeAgentError(RuntimeError):
    """Only stable public codes are exposed; transport diagnostics stay private."""

    def __init__(self, code: str, status: int = 0):
        self.code = code
        self.status = status
        super().__init__(code)


@dataclass(frozen=True)
class RuntimeTarget:
    container_id: str
    host: str
    port: int


@dataclass(frozen=True)
class RuntimeImage:
    image: str
    digest: str


@dataclass(frozen=True)
class RuntimeStatus:
    exists: bool
    running: bool
    healthy: bool | None
    target: RuntimeTarget | None
    error: str


class _RuntimeHTTPResponse(http.client.HTTPResponse):
    def _read_next_chunk_size(self):
        # CPython's int(line, 16) also accepts negative sizes, signs, prefixes
        # and underscores. A negative size can reach fp.read(-1) even when
        # HTTPResponse.read() received a positive limit. Validate before that
        # decoder can request any chunk payload from the underlying stream.
        line = self.fp.readline(_MAX_CHUNK_LINE_BYTES + 1)
        if len(line) > _MAX_CHUNK_LINE_BYTES:
            raise http.client.LineTooLong('chunk size')
        if not line.endswith(b'\r\n'):
            raise http.client.HTTPException('invalid chunk size')
        digits = line[:-2].split(b';', 1)[0]
        if not re.fullmatch(rb'[0-9a-fA-F]+', digits):
            raise http.client.HTTPException('invalid chunk size')
        significant = digits.lstrip(b'0') or b'0'
        if len(significant) > len(format(_MAX_RESPONSE_BYTES, 'x')):
            raise RuntimeAgentError('response_too_large', self.status)
        size = int(significant, 16)
        if size > _MAX_RESPONSE_BYTES:
            raise RuntimeAgentError('response_too_large', self.status)
        return size


class _UnixHTTPConnection(http.client.HTTPConnection):
    response_class = _RuntimeHTTPResponse

    def __init__(self, socket_path: str, timeout: float):
        super().__init__('localhost', timeout=timeout)
        self.socket_path = socket_path

    def connect(self):
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            sock.settimeout(self.timeout)
            sock.connect(self.socket_path)
        except BaseException:
            sock.close()
            raise
        self.sock = sock


def _json_object(body: bytes) -> dict:
    def pairs(values):
        result = {}
        for key, value in values:
            if key in result:
                raise ValueError('duplicate key')
            result[key] = value
        return result

    def constant(value):
        raise ValueError('nonfinite number')

    try:
        result = json.loads(body.decode('utf-8'), object_pairs_hook=pairs,
                            parse_constant=constant)
        if not isinstance(result, dict):
            raise ValueError('expected object')
        return result
    except (ValueError, UnicodeError, RecursionError):
        raise RuntimeAgentError('invalid_response') from None


class RuntimeAgentClient:
    def __init__(self, socket_path: str, secret_path: str, timeout: float = 30.0):
        if any(not isinstance(path, str) or not os.path.isabs(path) or '\0' in path
               for path in (socket_path, secret_path)):
            raise ValueError('runtime agent paths must be absolute')
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout <= 0:
            raise ValueError('runtime agent timeout must be finite and positive')
        # Read configuration lazily so importing the client has no config/DB effects.
        from app.config import settings
        self.instance_id = settings.docker_instance_id
        if not isinstance(self.instance_id, str) or not _INSTANCE_ID.fullmatch(self.instance_id):
            raise RuntimeAgentError('invalid_configuration')
        self.socket_path, self.timeout = socket_path, float(timeout)
        try:
            self._secret = Path(secret_path).read_bytes()
        except OSError:
            raise RuntimeAgentError('invalid_configuration') from None
        if len(self._secret) < 32:
            raise RuntimeAgentError('invalid_configuration')

    def _app_id(self, app) -> str:
        app_id = app if isinstance(app, str) else getattr(app, 'app_id', None)
        if not isinstance(app_id, str) or not _APP_ID.fullmatch(app_id):
            raise RuntimeAgentError('invalid_request')
        from app.runtime_agent_policy import app_container_name, PolicyError
        try:
            app_container_name(self.instance_id, app_id)
        except PolicyError:
            raise RuntimeAgentError('invalid_request') from None
        return app_id

    def _options(self, options, *, preparing=False) -> dict:
        if not isinstance(options, Mapping):
            raise RuntimeAgentError('invalid_request')
        data = dict(options)
        fields = {'runtime', 'memory', 'nano_cpus', 'pids', 'network'}
        if not preparing:
            fields |= {'internal_port', 'image', 'expected_digest'}
        runtime = data.get('runtime')
        if not isinstance(runtime, str) or runtime not in ({'python'} if preparing else {'python', 'oci'}) or data.keys() - fields:
            raise RuntimeAgentError('invalid_request')
        from app.runtime_agent_policy import validate_resource_options, PolicyError
        try:
            validate_resource_options(data, require_port=not preparing)
        except PolicyError:
            raise RuntimeAgentError('invalid_request') from None
        if 'network' in data:
            from app.config import settings
            if data['network'] != settings.docker_network_name:
                raise RuntimeAgentError('invalid_request')
        if not preparing and (type(data.get('internal_port')) is not int or not 1 <= data['internal_port'] <= 65535):
            raise RuntimeAgentError('invalid_request')
        if runtime == 'python' and {'image', 'expected_digest'} & data.keys():
            raise RuntimeAgentError('invalid_request')
        if runtime == 'oci' and (not isinstance(data.get('image'), str) or
                                  not isinstance(data.get('expected_digest'), str) or
                                  not re.fullmatch(r'sha256:[0-9a-f]{64}', data['expected_digest'])):
            raise RuntimeAgentError('invalid_request')
        return data

    def _request(self, method: str, target: str, data: dict | None = None) -> dict:
        body = b'' if data is None else json.dumps(data, ensure_ascii=False,
                                                  allow_nan=False, separators=(',', ':')).encode('utf-8')
        if len(body) > MAX_BODY_SIZE:
            raise RuntimeAgentError('request_too_large')
        timestamp, request_id = int(time.time()), secrets.token_hex(32)
        headers = {'Content-Type': 'application/json', 'Content-Length': str(len(body)),
                   TIMESTAMP_HEADER: str(timestamp), REQUEST_ID_HEADER: request_id,
                   SIGNATURE_HEADER: sign_request(self._secret, method, target,
                                                  timestamp, request_id, body)}
        connection = _UnixHTTPConnection(self.socket_path, self.timeout)
        try:
            connection.request(method, target, body=body, headers=headers)
            response = connection.getresponse()
            if response.length is not None and response.length > _MAX_RESPONSE_BYTES:
                raise RuntimeAgentError('response_too_large', response.status)
            raw = response.read(_MAX_RESPONSE_BYTES + 1)
            if len(raw) > _MAX_RESPONSE_BYTES:
                raise RuntimeAgentError('response_too_large', response.status)
            if response.length:
                raise RuntimeAgentError('invalid_response', response.status)
            if response.status != 200:
                code = _DEFAULT_ERRORS.get(response.status, 'runtime_unavailable')
                try:
                    error = _json_object(raw).get('error')
                    if isinstance(error, str) and error in _ERRORS.get(response.status, set()):
                        code = error
                except RuntimeAgentError:
                    pass
                raise RuntimeAgentError(code, response.status)
            return _json_object(raw)
        except TimeoutError:
            raise RuntimeAgentError('runtime_timeout') from None
        except http.client.HTTPException:
            raise RuntimeAgentError('invalid_response') from None
        except OSError:
            raise RuntimeAgentError('runtime_unavailable') from None
        finally:
            connection.close()

    def _target(self, app_id: str, data: dict) -> RuntimeTarget:
        if (set(data) != {'container_id', 'host', 'port', 'running', 'healthy'} or
                not isinstance(data['container_id'], str) or
                not re.fullmatch(r'[0-9a-f]{64}', data['container_id']) or
                data['host'] != f'mc-app-{self.instance_id}-{app_id}' or
                type(data['port']) is not int or not 1 <= data['port'] <= 65535 or
                type(data['running']) is not bool or
                (data['healthy'] is not None and type(data['healthy']) is not bool)):
            raise RuntimeAgentError('invalid_response')
        return RuntimeTarget(data['container_id'], data['host'], data['port'])

    @audit_runtime('image_import')
    def import_image(self, app, expected_ref, expected_digest='') -> RuntimeImage:
        from app.runtime_agent_policy import validate_image_reference, PolicyError
        app_id = self._app_id(app)
        try:
            reference = validate_image_reference(expected_ref)
        except PolicyError:
            raise RuntimeAgentError('invalid_request') from None
        if not isinstance(expected_digest, str) or (expected_digest and
                not re.fullmatch(r'sha256:[0-9a-f]{64}', expected_digest)):
            raise RuntimeAgentError('invalid_request')
        data = {'app_id': app_id, 'archive': 'image.tar', 'expected_ref': reference}
        if expected_digest:
            data['expected_digest'] = expected_digest
        result = self._request('POST', '/v1/images/import', data)
        if (set(result) != {'image', 'digest'} or
                result['image'] != f'microcapsule/{self.instance_id}/{app_id}:imported' or
                not isinstance(result['digest'], str) or
                not re.fullmatch(r'sha256:[0-9a-f]{64}', result['digest']) or
                (expected_digest and result['digest'] != expected_digest)):
            raise RuntimeAgentError('invalid_response')
        return RuntimeImage(result['image'], result['digest'])

    @audit_runtime('runtime_prepare')
    def prepare(self, app, options) -> None:
        app_id = self._app_id(app)
        result = self._request('POST', f'/v1/apps/{app_id}/prepare', self._options(options, preparing=True))
        if result != {'prepared': True} or type(result.get('prepared')) is not bool:
            raise RuntimeAgentError('invalid_response')

    @audit_runtime('container_create')
    def start(self, app, options) -> RuntimeTarget:
        app_id = self._app_id(app)
        data = self._options(options)
        if data['runtime'] == 'oci' and data['image'] != f'microcapsule/{self.instance_id}/{app_id}:imported':
            raise RuntimeAgentError('invalid_request')
        return self._target(app_id, self._request('POST', f'/v1/apps/{app_id}/start', data))

    def _mutation_body(self, expected_container_id):
        if expected_container_id is None:
            return {}
        if (not isinstance(expected_container_id, str) or
                not re.fullmatch(r'[a-f0-9]{64}', expected_container_id)):
            raise RuntimeAgentError('invalid_request')
        return {'expected_container_id': expected_container_id}

    @audit_runtime('container_stop')
    def stop(self, app, *, expected_container_id: str | None = None) -> None:
        app_id = self._app_id(app)
        result = self._request('POST', f'/v1/apps/{app_id}/stop', self._mutation_body(expected_container_id))
        if result != {'stopped': True} or type(result.get('stopped')) is not bool:
            raise RuntimeAgentError('invalid_response')

    @audit_runtime('container_remove')
    def remove(self, app, *, expected_container_id: str | None = None) -> None:
        app_id = self._app_id(app)
        body = self._mutation_body(expected_container_id)
        result = self._request('DELETE', f'/v1/apps/{app_id}', body or None)
        if result != {'removed': True} or type(result.get('removed')) is not bool:
            raise RuntimeAgentError('invalid_response')

    def status(self, app) -> RuntimeStatus:
        try:
            app_id = self._app_id(app)
            data = self._request('GET', f'/v1/apps/{app_id}/status')
            target = self._target(app_id, data)
            return RuntimeStatus(True, data['running'], data['healthy'], target, '')
        except RuntimeAgentError as exc:
            error = '' if exc.code == 'runtime_not_found' else exc.code
            return RuntimeStatus(False, False, None, None, error)

    def logs(self, app, limit: int = 1000, include_history: bool = False) -> str:
        """Return bounded current-container logs; history selection is agent-limited.

        The agent has no history query parameter. Both history values select its
        current container stream; callers may combine platform history separately.
        """
        app_id = self._app_id(app)
        if type(limit) is not int or not 1 <= limit <= 1000 or type(include_history) is not bool:
            raise RuntimeAgentError('invalid_request')
        data = self._request('GET', f'/v1/apps/{app_id}/logs?limit={limit}')
        if set(data) != {'logs'} or not isinstance(data['logs'], str):
            raise RuntimeAgentError('invalid_response')
        return data['logs']
