"""Resource admission, readiness and bounded filesystem accounting."""
import os
from pathlib import Path
import shutil
import socket
import threading
import time
import urllib.request

START_GATE = threading.BoundedSemaphore(1)
STOPPING = threading.Event()


def cpu_budget(app):
    if getattr(app, 'execution_mode', 'service') == 'service':
        return 0
    return max(1, int(app.max_cpu_time_s or 300))


def available_memory_mb():
    values = dict(line.split(':', 1) for line in Path('/proc/meminfo').read_text().splitlines())
    available = int(values['MemAvailable'].split()[0]) // 1024
    # Respect the service's aggregate MemoryMax as well as host availability.
    from app.services.sandbox import cgroup_base
    base = cgroup_base()
    if base:
        limit = Path(base, 'memory.max').read_text().strip()
        if limit != 'max':
            current = int(Path(base, 'memory.current').read_text())
            available = min(available, max(0, int(limit)-current)//1048576)
        apps_limit = Path(base, 'apps', 'memory.max')
        if apps_limit.is_file() and apps_limit.read_text().strip() != 'max':
            apps_free = int(apps_limit.read_text()) - int(Path(base, 'apps', 'memory.current').read_text())
            # check_memory subtracts reserve later; apps/ already excludes it.
            from app.config import settings
            available = min(available, max(0, apps_free)//1048576 + settings.platform_reserve_mb)
    return available


def check_memory(required_mb, reserve_mb=256):
    if available_memory_mb() < int(required_mb) + reserve_mb:
        raise RuntimeError(f'内存不足：应用需要 {required_mb} MiB，并需保留 {reserve_mb} MiB 平台运行空间')


def wait_ready(process, port, timeout, health_path=''):
    deadline = time.monotonic() + timeout
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    while True:
        rc = process.poll()
        if rc is not None:
            raise RuntimeError(f'应用在就绪前退出，退出码 {rc}')
        try:
            if health_path:
                with opener.open(f'http://127.0.0.1:{port}{health_path}', timeout=0.5) as response:
                    if 200 <= response.status < 300:
                        return
            else:
                with socket.create_connection(('127.0.0.1', port), timeout=0.25):
                    return
        except OSError:
            pass
        if time.monotonic() >= deadline:
            raise RuntimeError(f'应用就绪检查超时（{timeout} 秒）')
        time.sleep(0.1)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def directory_bytes(root):
    total = 0
    for directory, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = [d for d in dirs if not Path(directory,d).is_symlink()]
        for name in files:
            path=Path(directory,name)
            try:
                stat=path.lstat()
                if not path.is_symlink(): total += stat.st_size
            except FileNotFoundError:
                pass
    return total


def check_disk(path, incoming=0, reserve_mb=512):
    if shutil.disk_usage(path).free < incoming + reserve_mb*1048576:
        raise RuntimeError('磁盘空间不足，已保留平台运行空间并拒绝写入')


async def save_upload(upload, destination, limit):
    size=0
    created=False
    try:
        with open(destination, 'xb') as stream:
            created=True
            while chunk := await upload.read(1024*1024):
                size += len(chunk)
                if size > limit: raise ValueError('上传文件超过大小限制')
                check_disk(Path(destination).parent, len(chunk))
                stream.write(chunk)
        return size
    except Exception:
        if created:
            Path(destination).unlink(missing_ok=True)
        raise


def validate_app_options(config):
    mode = config.get('execution_mode', 'service')
    network = config.get('network_mode', 'shared')
    health = config.get('health_path', '')
    if mode not in ('service', 'task') or network not in ('shared', 'none'):
        raise ValueError('execution_mode 应为 service/task，network_mode 应为 shared/none')
    if mode == 'service' and network == 'none':
        raise ValueError('无网络模式仅支持 task；Web 服务需要回环代理')
    if not isinstance(health, str) or (health and (not health.startswith('/') or health.startswith('//') or any(c in health for c in '\r\n'))):
        raise ValueError('health_path 必须为本地绝对路径')
    web_ui = config.get('web_ui', mode == 'service')
    if type(web_ui) is not bool or (mode == 'task' and web_ui):
        raise ValueError('任务模式没有网页界面，web_ui 必须为 false')
    report_enabled = config.get('report_enabled', False)
    if type(report_enabled) is not bool or (mode != 'service' and report_enabled):
        raise ValueError('report_enabled 必须为布尔值，且仅常驻服务可生成报表')
    values = {}
    for name, default, low, high in [('restart_limit',0,0,5), ('max_disk_mb',1024,64,102400), ('max_memory_mb',256,64,65536), ('max_cpu_time_s',300,1,86400)]:
        value = config.get(name, default)
        if isinstance(value, bool) or not isinstance(value,int) or not low <= value <= high:
            raise ValueError(f'{name} 必须为 {low} 到 {high} 的整数')
        if name in ('restart_limit','max_disk_mb'): values[name]=value
    return dict(execution_mode=mode, web_ui=web_ui, report_enabled=report_enabled, network_mode=network, health_path=health, **values)


def frontend_headers(enabled):
    if not enabled:
        return {}
    return {
        'Content-Security-Policy': "sandbox allow-scripts; default-src 'none'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; font-src 'self'; connect-src 'none'; form-action 'none'; frame-ancestors 'self'; base-uri 'self'",
        'Referrer-Policy': 'no-referrer',
        'X-Content-Type-Options': 'nosniff',
    }

# Serialize stop/start/restart for the same app; RLock permits restart -> stop.
_operation_locks = {}
_operation_guard = threading.Lock()


def app_operation_lock(app_id):
    with _operation_guard:
        return _operation_locks.setdefault(app_id, threading.RLock())


def serialized_app(function):
    from functools import wraps
    @wraps(function)
    def wrapped(app, *args, **kwargs):
        with app_operation_lock(app.app_id):
            # A request may have waited behind another lifecycle operation.
            # Reload its row so it cannot act on stale running/stopped state.
            from app.models.app import MicroApp
            db = args[0] if args else kwargs.get('db')
            if db is not None and isinstance(app, MicroApp):
                db.refresh(app)
            return function(app, *args, **kwargs)
    return wrapped
