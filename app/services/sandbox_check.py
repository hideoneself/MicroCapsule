"""On-host verification using the same Bubblewrap policy and cgroup launcher."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import uuid

from app.config import settings
from app.services.bubblewrap import build_command, clean_environment, launcher_command
from app.services.sandbox import setup_cgroup, SandboxError


def check_sandbox(*, exercise_limits=False):
    if settings.docker_enabled:
        from app.services.runtime_agent_client import RuntimeAgentClient, RuntimeAgentError
        try:
            client = RuntimeAgentClient(settings.docker_agent_socket, settings.docker_agent_secret)
            result = client._request('GET', '/v1/health')
            if result != {'ok': True} or result.get('ok') is not True:
                raise SandboxError('invalid_response')
        except RuntimeAgentError as error:
            raise SandboxError(error.code) from None
        return {'runtime': 'docker', 'agent': 'ok'}
    if sys.platform != 'linux':
        raise SandboxError('Bubblewrap isolation checks require the Ubuntu host')
    if settings.container_runtime != 'bwrap':
        raise SandboxError('Python applications require container_runtime=bwrap')
    probe_id = 'probe-' + uuid.uuid4().hex
    cgroup = ''
    with tempfile.TemporaryDirectory(prefix=probe_id, dir=settings.apps_dir) as app_dir, \
         tempfile.TemporaryDirectory(prefix='sandbox-private-', dir=settings.data_dir) as private_dir:
        secret = Path(private_dir, 'canary')
        secret.write_text('must-not-be-visible')
        cgroup = setup_cgroup(probe_id, 64)
        if not cgroup:
            raise SandboxError('cgroup delegation unavailable; run under Delegate=cpu memory pids and DelegateSubgroup=platform')
        try:
            host_pid_ns = os.readlink('/proc/self/ns/pid')
            check = '''
import json, os, pathlib, resource
root, secret, host_ns = %r, %r, %r
assert not pathlib.Path(secret).exists(), 'platform data exposed'
assert not pathlib.Path('/etc/shadow').exists(), 'host configuration exposed'
assert not pathlib.Path('/sys/fs/cgroup').exists(), 'host cgroup exposed'
assert os.readlink('/proc/self/ns/pid') != host_ns, 'host PID namespace exposed'
assert 'MICROCAPSULE_PROBE_SECRET' not in os.environ, 'host environment exposed'
assert resource.getrlimit(resource.RLIMIT_CPU) == (10, 10), 'CPU time limit missing'
pathlib.Path(root, 'output').write_text('writable')
print(json.dumps({'filesystem': 'ok', 'pid_namespace': 'ok', 'environment': 'ok', 'cpu_time': 'ok'}))
''' % (app_dir, str(secret), host_pid_ns)
            python = getattr(sys, '_base_executable', sys.executable)
            env = clean_environment()
            env['MICROCAPSULE_PROBE_SECRET'] = 'must-not-be-visible'
            command = launcher_command(build_command([python, '-I', '-S', '-c', check],
                                                      app_dir, share_net=settings.container_share_net), cgroup, 10)
            result = subprocess.run(command, capture_output=True, text=True, timeout=20, env=env)
            if result.returncode:
                raise SandboxError('Bubblewrap isolation check failed: ' + result.stderr[-2000:])
            report = json.loads(result.stdout)
            limits = {name: Path(cgroup, name).read_text().strip()
                      for name in ('memory.max', 'cpu.max', 'pids.max', 'memory.swap.max')}
            if limits['memory.max'] != '67108864' or limits['memory.swap.max'] != '0':
                raise SandboxError('Memory cgroup limits were not applied')
            report['limits'] = limits
            if exercise_limits:
                # Kill only this 64 MiB probe group; the platform stays in its own leaf.
                command = launcher_command(build_command([
                    python, '-I', '-S', '-c', 'x=bytearray(128*1024*1024); print("unexpected-success")'
                ], app_dir, share_net=False), cgroup, 10)
                result = subprocess.run(command, capture_output=True, text=True, timeout=20, env=clean_environment())
                events = dict(line.split() for line in Path(cgroup, 'memory.events').read_text().splitlines())
                if result.returncode == 0 or int(events.get('oom_kill', '0')) == 0:
                    raise SandboxError('Memory stress probe did not trigger cgroup OOM termination')
                report['memory_oom_enforcement'] = 'ok'
            return report
        finally:
            if cgroup:
                Path(cgroup, 'cgroup.kill').write_text('1')
                for _ in range(100):
                    if not Path(cgroup, 'cgroup.procs').read_text().strip():
                        break
                    time.sleep(0.02)
                Path(cgroup).rmdir()
