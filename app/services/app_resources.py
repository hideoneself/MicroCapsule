"""Bounded, read-only metrics for persisted application runtimes."""
from __future__ import annotations

from bisect import bisect_right
from collections import OrderedDict, defaultdict
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import math
import os
from pathlib import Path, PurePosixPath
import re
import stat
import threading
import time

from app.config import settings


def _number(value, maximum):
    try:
        value = float(value)
        return min(max(value, 0.0), maximum) if math.isfinite(value) else None
    except (TypeError, ValueError, OverflowError):
        return None


@dataclass(frozen=True)
class ResourceUsage:
    state: str
    cpu_percent: float | None = None
    memory_mb: float | None = None
    sampled_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    def __post_init__(self):
        state = self.state if self.state in ('running', 'stopped', 'unavailable') else 'unavailable'
        object.__setattr__(self, 'state', state)
        object.__setattr__(self, 'cpu_percent', _number(self.cpu_percent, 100) if state == 'running' else None)
        object.__setattr__(self, 'memory_mb', _number(self.memory_mb, 16777216) if state == 'running' else None)

    def to_dict(self):
        return asdict(self)


@dataclass
class _ReadBudget:
    remaining: int
    deadline: float
    clock: object

    def check(self):
        if self.remaining <= 0 or self.clock() > self.deadline:
            raise ValueError('resource budget exceeded')


@dataclass(frozen=True)
class _Process:
    pid: int
    ppid: int
    ticks: int
    start: int


@dataclass(frozen=True)
class _Snapshot:
    sample_time: float
    members: dict[int, tuple[int, int]]  # pid -> (start time, CPU ticks)
    root_pid: int
    root_start_time: int


class NativeProcessSampler:
    """Sample Linux process trees without sleeping or trusting a PID alone.

    The sandbox already requires a cgroup named <delegated>/apps/<app_id>.
    Verify that ownership throughout collection, and retain root start time
    alongside the CPU baseline so a rejected sample cannot bless a reused PID.
    """

    def __init__(self, proc_root='/proc', clock_ticks=None, page_size=None,
                 monotonic=time.monotonic, max_cache_entries=1024, *, cpu_count=None,
                 cgroup_root='/sys/fs/cgroup', cache_ttl=30.0, max_processes=512, max_scan_entries=8192,
                 max_file_bytes=4096, max_read_bytes=2097152, max_duration=0.25):
        self.proc_root = Path(proc_root)
        self.cgroup_root = Path(cgroup_root)
        self.clock_ticks = clock_ticks or self._sysconf('SC_CLK_TCK', 100)
        self.page_size = page_size or self._sysconf('SC_PAGE_SIZE', 4096)
        self.cpu_count = max(1, cpu_count or os.cpu_count() or 1)
        self.monotonic = monotonic
        self.max_cache_entries = max(1, max_cache_entries)
        self.cache_ttl = cache_ttl
        self.max_processes = max_processes
        self.max_scan_entries = max_scan_entries
        self.max_file_bytes = max_file_bytes
        self.max_read_bytes = max_read_bytes
        self.max_duration = max_duration
        self._cache = OrderedDict()
        self._lock = threading.Lock()

    @staticmethod
    def _sysconf(name, fallback):
        try:
            return os.sysconf(name)
        except (AttributeError, OSError, ValueError):
            return fallback

    def _read(self, path, budget):
        budget.check()
        limit = min(self.max_file_bytes, budget.remaining)
        descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        try:
            if not stat.S_ISREG(os.fstat(descriptor).st_mode):
                raise ValueError('invalid proc file')
            value = bytearray()
            while len(value) <= limit:
                budget.check()
                chunk = os.read(descriptor, limit + 1 - len(value))
                if not chunk:
                    break
                value.extend(chunk)
        finally:
            os.close(descriptor)
        budget.remaining -= len(value)
        if len(value) > limit:
            raise ValueError('oversized proc file')
        budget.check()
        return bytes(value)

    def _process(self, pid, budget):
        value = self._read(self.proc_root / str(pid) / 'stat', budget)
        # comm is uninterpreted bytes and may contain non-ASCII and ')'.
        closing = value.rfind(b')')
        if closing < 0 or not value.startswith(f'{pid} ('.encode('ascii')):
            raise ValueError('invalid process stat')
        fields = value[closing + 1:].split()
        ppid, utime, stime, start = (int(fields[i]) for i in (1, 11, 12, 19))
        if min(ppid, utime, stime, start) < 0 or start == 0:
            raise ValueError('invalid process stat')
        return _Process(pid, ppid, utime + stime, start)

    def _cgroup(self, path, budget):
        lines = self._read(path, budget).decode('ascii').splitlines()
        unified = [line[3:] for line in lines if line.startswith('0::')]
        if len(unified) != 1:
            raise ValueError('missing unified cgroup')
        group = PurePosixPath(unified[0])
        if not group.is_absolute() or '..' in group.parts:
            raise ValueError('invalid cgroup')
        return group

    def _expected_cgroup(self, app_id, budget):
        if not isinstance(app_id, str) or re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}', app_id) is None:
            raise ValueError('invalid app identity')
        base = self._cgroup(self.proc_root / 'self' / 'cgroup', budget)
        if base.name == 'platform':
            base = base.parent
        return base / 'apps' / app_id

    def _owned(self, pid, group, budget):
        return self._cgroup(self.proc_root / str(pid) / 'cgroup', budget) == group

    def _collect(self, root, group, budget):
        children = defaultdict(list)
        # The kernel enumerates exactly this delegated cgroup. Membership is
        # only a discovery hint: every PPID edge and contributor is rechecked.
        path = self.cgroup_root / group.relative_to('/') / 'cgroup.procs'
        candidates = self._read(path, budget).split()
        if len(candidates) > self.max_scan_entries or str(root.pid).encode() not in candidates:
            raise ValueError('invalid cgroup membership')
        for raw_pid in candidates:
            if not raw_pid.isdigit():
                raise ValueError('invalid cgroup PID')
            pid = int(raw_pid)
            if pid == root.pid:
                continue
            try:
                process = self._process(pid, budget)
            except (FileNotFoundError, ProcessLookupError):
                continue
            children[process.ppid].append(process)

        pending, visited = [root], set()
        members, total_pages = {}, 0
        while pending:
            budget.check()
            process = pending.pop()
            if process.pid in visited:
                continue
            visited.add(process.pid)
            if len(visited) > self.max_processes:
                raise ValueError('process tree limit exceeded')
            try:
                if process.start < root.start or not self._owned(process.pid, group, budget):
                    continue
                memory = self._read(self.proc_root / str(process.pid) / 'statm', budget).split()
                pages = int(memory[1])
                if pages < 0:
                    raise ValueError('invalid process memory')
                # PID reuse between enumeration and RSS must not count a new
                # process or let it supply a new PPID edge into our tree.
                current = self._process(process.pid, budget)
                if (current.start != process.start or current.ppid != process.ppid
                        or not self._owned(process.pid, group, budget)):
                    raise ValueError('process identity changed')
            except (FileNotFoundError, ProcessLookupError):
                if process.pid == root.pid:
                    raise
                continue
            members[current.pid] = current
            total_pages += pages
            pending.extend(children.get(process.pid, ()))
        if root.pid not in members:
            raise ValueError('missing process root')
        # Recheck every contributor after all RSS reads: an earlier member
        # may have moved or its PID may have been reused while reading a peer.
        for process in members.values():
            current = self._process(process.pid, budget)
            if (current.start != process.start or current.ppid != process.ppid
                    or not self._owned(process.pid, group, budget)):
                raise ValueError('process identity changed')
        return {pid: (process.start, process.ticks) for pid, process in members.items()}, total_pages

    def sample(self, app, now=None):
        if getattr(app, 'status', None) != 'running':
            if self._lock.acquire(timeout=self.max_duration):
                try:
                    self._cache.pop(app.app_id, None)
                finally:
                    self._lock.release()
            return ResourceUsage('stopped')
        pid = getattr(app, 'pid', None)
        if type(pid) is not int or pid <= 0:
            return ResourceUsage('unavailable')
        # Lock wait is bounded too; collection stays synchronous and cannot
        # leave worker threads running after a request's deadline.
        if not self._lock.acquire(timeout=self.max_duration):
            return ResourceUsage('unavailable')
        try:
            sampled = self.monotonic() if now is None else float(now)
            if not math.isfinite(sampled):
                return ResourceUsage('unavailable')
            for key, previous in list(self._cache.items()):
                if sampled - previous.sample_time > self.cache_ttl:
                    del self._cache[key]
            previous = self._cache.get(app.app_id)
            budget = _ReadBudget(self.max_read_bytes, self.monotonic() + self.max_duration, self.monotonic)
            root = self._process(pid, budget)
            if previous and previous.root_pid == pid and previous.root_start_time != root.start:
                return ResourceUsage('unavailable')
            group = self._expected_cgroup(app.app_id, budget)
            if not self._owned(pid, group, budget):
                return ResourceUsage('unavailable')
            members, pages = self._collect(root, group, budget)
            cpu = None
            if previous and (previous.root_pid, previous.root_start_time) == (pid, root.start):
                elapsed = sampled - previous.sample_time
                if elapsed > 0:
                    # Only identities present in both samples have a CPU
                    # interval. Joining/reused PIDs establish fresh baselines;
                    # departed members cannot erase surviving members' work.
                    delta = sum(max(0, ticks - previous.members[member_pid][1])
                                for member_pid, (start, ticks) in members.items()
                                if member_pid in previous.members
                                and previous.members[member_pid][0] == start)
                    cpu = delta / self.clock_ticks / elapsed / self.cpu_count * 100
            self._cache[app.app_id] = _Snapshot(sampled, members, pid, root.start)
            self._cache.move_to_end(app.app_id)
            while len(self._cache) > self.max_cache_entries:
                self._cache.popitem(last=False)
            return ResourceUsage('running', cpu, pages * self.page_size / 1048576)
        except (OSError, ValueError, IndexError, UnicodeError, OverflowError):
            return ResourceUsage('unavailable')
        finally:
            self._lock.release()


_native_sampler = NativeProcessSampler()


def bounded_directory_mb(root, *, max_entries=8192, max_seconds=0.2):
    """Count regular files without following links or spending unbounded time on NAS trees."""
    deadline = time.monotonic() + max_seconds
    pending = [Path(root)]
    total = 0
    seen = 0
    try:
        if pending[0].is_symlink() or not pending[0].is_dir():
            return None
        while pending:
            if time.monotonic() >= deadline:
                return None
            with os.scandir(pending.pop()) as entries:
                for entry in entries:
                    seen += 1
                    if seen > max_entries or time.monotonic() >= deadline:
                        return None
                    info = entry.stat(follow_symlinks=False)
                    if stat.S_ISDIR(info.st_mode):
                        pending.append(Path(entry.path))
                    elif stat.S_ISREG(info.st_mode):
                        total += info.st_size
        return round(total / 1048576, 1)
    except (OSError, ValueError):
        return None


def sample_docker_resources(app, db):
    """Docker resource collection is unavailable in this release."""
    return ResourceUsage('unavailable')


_last_native_app = OrderedDict()
_cursor_lock = threading.Lock()


def sample_visible_resources(apps, db, viewer_id=0) -> dict[str, dict]:
    """Caller supplies only DB rows already filtered by visible_apps()."""
    items = {}
    deadline = time.monotonic() + 1.0
    native = []
    other = []
    for app in apps:
        if app.status == 'running' and app.runtime_type == 'python' and not settings.docker_enabled:
            native.append(app)
        else:
            other.append(app)
    native.sort(key=lambda app: app.app_id)
    with _cursor_lock:
        offset = bisect_right(native, _last_native_app.get(viewer_id, ''), key=lambda app: app.app_id)
    last_attempt = None
    for app in native[offset:] + native[:offset] + other:
        try:
            if getattr(app, 'status', None) != 'running':
                usage = ResourceUsage('stopped')
            elif time.monotonic() >= deadline:
                usage = ResourceUsage('unavailable')
            elif settings.docker_enabled:
                usage = sample_docker_resources(app, db)
            elif getattr(app, 'runtime_type', None) == 'python':
                last_attempt = app.app_id
                usage = _native_sampler.sample(app)
            else:
                usage = ResourceUsage('unavailable')
            items[app.app_id] = usage.to_dict()
        except Exception:
            # Never expose runtime errors, PIDs, paths or container identifiers.
            items[app.app_id] = ResourceUsage('unavailable').to_dict()
    if last_attempt is not None:
        with _cursor_lock:
            _last_native_app[viewer_id] = last_attempt
            _last_native_app.move_to_end(viewer_id)
            if len(_last_native_app) > 1024:
                _last_native_app.popitem(last=False)
    return items
