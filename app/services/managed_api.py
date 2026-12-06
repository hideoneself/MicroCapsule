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

    def redeem(self, token):
        with self._lock:
            item = self._entries.pop(token, None)
            return item[1] if item and item[0] > self._clock() else None

    def discard(self, token):
        with self._lock:
            self._entries.pop(token, None)


leases = LeaseStore()
