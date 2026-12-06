"""Fixed, versioned read operations and single-use adapter leases."""

from dataclasses import dataclass
import re
import secrets
from threading import Lock
from time import monotonic

MYSQL_APP = "mysql-reader"
MYSQL_READER_VERSION = "1.3.0"
MYSQL_ROWS = "mysql-rows-v1"
MYSQL_ADAPTER_PATH = "/__microcapsule_api__/v1/rows"
_IDENTIFIER = re.compile(r"[A-Za-z0-9_]{1,64}")


def validate_scope(scope):
    if not isinstance(scope, dict) or set(scope) != {"table", "columns", "filters"}:
        raise ValueError("数据范围必须包含表、字段和过滤条件")
    table, columns, filters = (scope[key] for key in ("table", "columns", "filters"))
    def identifier(value):
        return isinstance(value, str) and _IDENTIFIER.fullmatch(value) is not None
    if not identifier(table):
        raise ValueError("数据表名称无效")
    if (not isinstance(columns, list) or not 1 <= len(columns) <= 100
            or not all(map(identifier, columns)) or len(set(columns)) != len(columns)):
        raise ValueError("字段列表无效")
    if not isinstance(filters, list) or len(filters) > 10:
        raise ValueError("最多 10 条等值过滤条件")
    for rule in filters:
        if (not isinstance(rule, dict) or set(rule) != {"column", "op", "value"}
                or not identifier(rule["column"]) or rule["op"] != "eq"
                or type(rule["value"]) not in (str, int) or len(str(rule["value"])) > 255):
            raise ValueError("行过滤只支持字段等于文本或整数值")
    return scope


@dataclass(frozen=True)
class QueryLease:
    scope: dict
    page: int
    size: int
    app_id: str = MYSQL_APP
    operation: str = MYSQL_ROWS


class LeaseStore:
    def __init__(self, clock=monotonic):
        self._clock = clock
        self._entries = {}
        self._lock = Lock()

    def issue(self, lease):
        token = secrets.token_urlsafe(32)
        with self._lock:
            now = self._clock()
            self._entries = {key: item for key, item in self._entries.items() if item[0] > now}
            if len(self._entries) >= 16:
                raise RuntimeError("请求数量超限")
            self._entries[token] = now + 15, lease
        return token

    def redeem(self, token, app_id=MYSQL_APP, operation=MYSQL_ROWS):
        with self._lock:
            item = self._entries.get(token)
            if not item or item[0] <= self._clock():
                self._entries.pop(token, None)
                return None
            lease = item[1]
            if (lease.app_id, lease.operation) != (app_id, operation):
                return None
            self._entries.pop(token)
            return lease

    def discard(self, token):
        with self._lock:
            self._entries.pop(token, None)


leases = LeaseStore()


@dataclass(frozen=True)
class ManagedOperation:
    app_id: str
    operation: str
    label: str
    adapter_path: str
    scope_mode: str
    grant_key: str


def registered_operations(app, apps_dir):
    """Accept only app-declared, version-bound operations using the lease protocol."""
    import hashlib
    import json
    import os
    import stat
    from pathlib import Path

    if app.runtime_type != "python":
        return []
    if app.app_id == MYSQL_APP and app.version == MYSQL_READER_VERSION:
        return [ManagedOperation(app.app_id, MYSQL_ROWS, "分页读取 MySQL 数据", MYSQL_ADAPTER_PATH, "rows", MYSQL_ROWS)]
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", app.app_id):
        return []
    root = Path(apps_dir) / app.app_id
    if root.is_symlink() or not root.is_dir():
        return []
    try:
        fd = os.open(root / "managed_apis.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as source:
            if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                return []
            raw = source.read(16385)
        data = json.loads(raw) if len(raw) <= 16384 else None
    except (OSError, ValueError):
        return []
    if (not isinstance(data, dict) or data.get("version") != app.version
            or not isinstance(data.get("operations"), list) or len(data["operations"]) > 20):
        return []
    operations = {}
    for item in data["operations"]:
        if not isinstance(item, dict) or set(item) != {"id", "label"}:
            return []
        key, label = item["id"], item["label"]
        if (not isinstance(key, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,31}", key)
                or not isinstance(label, str) or not 1 <= len(label.strip()) <= 80 or key in operations):
            return []
        digest = hashlib.sha256(raw).hexdigest()[:24]
        operations[key] = ManagedOperation(app.app_id, key, label.strip(),
            "/__microcapsule_api__/v1/" + key, "fixed", key + "@" + digest)
    return list(operations.values())
