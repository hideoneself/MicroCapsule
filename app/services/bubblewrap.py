"""Minimal Bubblewrap policy and trusted pre-exec resource launcher.

This module is stdlib-only: it is also executed with ``python -I -S`` before
any untrusted application or dependency code is allowed to run.
"""
from __future__ import annotations

import argparse
import ctypes
import os
from pathlib import Path
import resource
import sys


def build_command(command, app_dir, *, share_net=True, port=5000):
    app_dir = os.path.abspath(app_dir)
    if app_dir == '/' or any(app_dir == p or app_dir.startswith(p + '/') for p in ('/usr', '/lib', '/lib64', '/etc', '/proc', '/sys', '/dev')):
        raise ValueError('Application directory must be outside system runtime mounts')
    args = ['/usr/bin/bwrap', '--unshare-user', '--unshare-pid', '--unshare-ipc',
            '--unshare-uts', '--unshare-cgroup', '--disable-userns', '--cap-drop', 'ALL',
            '--die-with-parent', '--new-session', '--clearenv']
    if share_net:
        args += ['--share-net']
    else:
        args += ['--unshare-net']
    # Start from an empty root. Never bind the platform, /etc, /var, /sys or HOME.
    args += ['--ro-bind', '/usr', '/usr',
             '--ro-bind-try', '/lib', '/lib', '--ro-bind-try', '/lib64', '/lib64',
             '--symlink', 'usr/bin', '/bin', '--symlink', 'usr/sbin', '/sbin',
             '--proc', '/proc', '--dev', '/dev', '--tmpfs', '/tmp', '--tmpfs', '/run',
             '--dir', '/etc', '--dir', '/home', '--dir', '/home/app']
    # Only the specific files needed for name resolution, TLS and time zones.
    for path in ('/etc/resolv.conf', '/etc/hosts', '/etc/nsswitch.conf',
                 '/etc/ssl/certs', '/etc/localtime', '/etc/ld.so.cache'):
        args += ['--ro-bind-try', path, path]
    args += ['--bind', app_dir, app_dir, '--symlink', app_dir, '/app',
             '--chdir', app_dir,
             '--setenv', 'PATH', app_dir + '/venv/bin:/usr/bin:/bin',
             '--setenv', 'HOME', '/home/app', '--setenv', 'LANG', 'C.UTF-8',
             '--setenv', 'USER', 'app', '--setenv', 'LOGNAME', 'app',
             '--setenv', 'PYTHONUNBUFFERED', '1', '--setenv', 'PYTHONNOUSERSITE', '1',
             '--setenv', 'APP_PORT', str(port),
             '--setenv', 'APP_HOST', '127.0.0.1' if share_net else '0.0.0.0',
             '--']
    return args + list(command)


def launcher_command(command, cgroup, cpu_seconds):
    # -I -S excludes application paths, .pth files and platform site packages.
    return [getattr(sys, '_base_executable', sys.executable), '-I', '-S',
            str(Path(__file__).resolve()), '--cgroup', cgroup,
            '--cpu', str(int(cpu_seconds)), '--'] + list(command)


def clean_environment():
    return {'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8'}


def apply_limits(cgroup, cpu_seconds):
    if sys.platform != 'linux':
        raise RuntimeError('Bubblewrap resource launcher requires Linux')
    if not cgroup or not Path(cgroup, 'cgroup.procs').is_file():
        raise RuntimeError('A delegated cgroup is required')
    # Join BEFORE exec/fork of bwrap: every child inherits these restrictions.
    with open(Path(cgroup, 'cgroup.procs'), 'w') as stream:
        stream.write(str(os.getpid()))
    if cpu_seconds < 0:
        raise ValueError('CPU time limit cannot be negative')
    if cpu_seconds:
        resource.setrlimit(resource.RLIMIT_CPU, (cpu_seconds, cpu_seconds))
    resource.setrlimit(resource.RLIMIT_NOFILE, (1024, 1024))
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(38, 1, 0, 0, 0) != 0:  # PR_SET_NO_NEW_PRIVS
        raise OSError(ctypes.get_errno(), 'Unable to set no_new_privs')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--cgroup', required=True)
    parser.add_argument('--cpu', type=int, required=True)
    parser.add_argument('command', nargs=argparse.REMAINDER)
    args = parser.parse_args()
    command = args.command[1:] if args.command[:1] == ['--'] else args.command
    if not command or command[0] != '/usr/bin/bwrap':
        raise ValueError('Only Bubblewrap execution is allowed')
    apply_limits(args.cgroup, args.cpu)
    os.execve(command[0], command, clean_environment())


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        print('Sandbox launch refused: ' + str(error), file=sys.stderr)
        sys.exit(125)
