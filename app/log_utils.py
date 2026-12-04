"""
日志工具模块

提供 DailyRotatingFileHandler 和日志路径辅助函数。
所有日志文件统一命名格式: {name}.YYYY-MM-DD.log
"""
import datetime
import logging
import os
from typing import Optional


def today_str() -> str:
    return datetime.datetime.now().strftime("%Y-%m-%d")


def local_day_utc_bounds():
    """Match the server-local date used by daily file rotation; DB stores UTC."""
    day = datetime.date.today()
    start = datetime.datetime.combine(day, datetime.time()).astimezone(datetime.timezone.utc)
    end = datetime.datetime.combine(day + datetime.timedelta(days=1), datetime.time()).astimezone(datetime.timezone.utc)
    return start, end


def dated_log_files(logs_dir, basename=None, include_history=False):
    import re
    pattern = re.compile(r"^(.+)\.(\d{4}-\d{2}-\d{2})(?:\.(\d+))?\.log$")
    files = []
    if not os.path.isdir(logs_dir):
        return files
    for name in os.listdir(logs_dir):
        match = pattern.fullmatch(name)
        if not match or (basename is not None and match[1] != basename):
            continue
        if not include_history and match[2] != today_str():
            continue
        path = os.path.join(logs_dir, name)
        if os.path.isfile(path) and not os.path.islink(path):
            files.append((match[2], int(match[3]) if match[3] else float('inf'), name, path))
    return [(name, path) for _, _, name, path in sorted(files)]


def tail_dated_logs(logs_dir, basename, limit, include_history=False):
    collected = []
    for _, path in reversed(dated_log_files(logs_dir, basename, include_history)):
        remaining = limit - len(collected)
        if remaining <= 0:
            break
        collected = tail_file_lines(path, remaining) + collected
    return collected


def dated_log_summary(logs_dir, basename, limit, include_history=False):
    files = dated_log_files(logs_dir, basename, include_history)
    total = 0
    for _, path in files:
        try:
            with open(path, 'r', encoding='utf-8', errors='replace') as stream:
                total += sum(1 for _ in stream)
        except OSError:
            continue
    lines = tail_dated_logs(logs_dir, basename, limit, include_history)
    return {"content": "\n".join(lines), "total_lines": total, "shown_lines": len(lines)}


def get_platform_log_path(logs_dir: str) -> str:
    """获取当前日期的平台日志路径"""
    return os.path.join(logs_dir, f"platform.{today_str()}.log")


def get_app_log_path(logs_dir: str, app_id: str) -> str:
    """获取当前日期的微应用日志路径"""
    return os.path.join(logs_dir, f"{app_id}.{today_str()}.log")


def get_audit_log_path(logs_dir: str) -> str:
    """获取当前日期的审计日志路径"""
    return os.path.join(logs_dir, f"audit.{today_str()}.log")


def tail_file_lines(path: str, max_lines: int, chunk_size: int = 8192) -> list:
    """
    从文件末尾高效读取至多 max_lines 行，避免整文件载入内存。

    按块从文件尾部向前读取，直到累计换行数超过 max_lines，再返回
    原始顺序的最后 max_lines 行。文件不存在/不可读时返回空列表。
    """
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            remaining = f.tell()
            blocks = []
            newline_count = 0
            while remaining > 0 and newline_count <= max_lines:
                to_read = min(chunk_size, remaining)
                remaining -= to_read
                f.seek(remaining)
                chunk = f.read(to_read)
                blocks.append(chunk)
                newline_count += chunk.count(b"\n")
            data = b"".join(reversed(blocks))
        return data.decode("utf-8", errors="replace").splitlines()[-max_lines:]
    except (IOError, OSError):
        return []


_audit_logger: Optional[logging.Logger] = None


def get_audit_logger(
    logs_dir: str,
    max_bytes: int = 50 * 1024 * 1024,
    backup_days: int = 15,
) -> logging.Logger:
    """
    获取审计日志 Logger 单例。
    审计日志写入独立的 audit.YYYY-MM-DD.log 文件，记录用户登录和应用操作。
    """
    global _audit_logger
    if _audit_logger is not None:
        return _audit_logger

    _audit_logger = logging.getLogger("microcapsule.audit")
    _audit_logger.setLevel(logging.INFO)
    _audit_logger.propagate = False  # 不传播到根 Logger，避免重复写入 platform.log

    handler = DailyRotatingFileHandler(
        log_dir=logs_dir,
        basename="audit",
        backup_days=backup_days,
        max_bytes=max_bytes,
        encoding="utf-8",
    )
    handler.setFormatter(logging.Formatter(
        "[%(asctime)s] AUDIT %(message)s"
    ))
    _audit_logger.addHandler(handler)

    return _audit_logger


class DailyRotatingFileHandler(logging.Handler):
    """
    每天自动切换日志文件，格式为 {basename}.YYYY-MM-DD.log。

    与 TimedRotatingFileHandler 的区别：
    - 日志文件名始终包含日期，不依赖午夜轮转
    - 每次 emit 时检测日期变化，跨天自动切换文件
    """

    def __init__(
        self,
        log_dir: str,
        basename: str,
        backup_days: int = 15,
        max_bytes: int = 0,
        encoding: str = "utf-8",
    ):
        super().__init__()
        self.log_dir = log_dir
        self.basename = basename
        self.backup_days = backup_days
        self.max_bytes = max_bytes
        self.encoding = encoding
        self._current_date: str | None = None
        self._current_stream = None
        self._current_bytes = 0

    def _get_date(self) -> str:
        return today_str()

    def _get_file_path(self) -> str:
        return os.path.join(self.log_dir, f"{self.basename}.{self._get_date()}.log")

    def _open(self):
        if self._current_stream:
            self._current_stream.close()
        path = self._get_file_path()
        os.makedirs(self.log_dir, exist_ok=True)
        self._current_stream = open(path, "a", encoding=self.encoding)
        try:
            self._current_bytes = os.path.getsize(path)
        except OSError:
            self._current_bytes = 0
        self._current_date = self._get_date()

    def _rotate(self):
        """按大小轮转：{basename}.{date}.log → {basename}.{date}.N.log"""
        if self._current_stream:
            self._current_stream.close()
            self._current_stream = None
        date_str = self._get_date()
        base = os.path.join(self.log_dir, f"{self.basename}.{date_str}")
        index = 1
        while os.path.exists(f"{base}.{index}.log"):
            index += 1
        try:
            os.replace(f"{base}.log", f"{base}.{index}.log")
        except OSError:
            pass
        self._current_date = None  # 下次 emit 重新打开
        self._current_bytes = 0

    def emit(self, record: logging.LogRecord):
        try:
            if self._get_date() != self._current_date or self._current_stream is None:
                self._open()
            msg = self.format(record)
            if (
                self.max_bytes > 0
                and self._current_stream is not None
                and self._current_bytes + len(msg) + 1 > self.max_bytes
            ):
                self._rotate()
                self._open()
            self._current_stream.write(msg + "\n")
            self._current_bytes += len(msg) + 1
            self._current_stream.flush()
        except Exception:
            self.handleError(record)

    def close(self):
        if self._current_stream:
            self._current_stream.close()
            self._current_stream = None
        super().close()

    def do_rollover(self):
        """强制轮转（关闭当前文件，下次 emit 时会按日期新建）"""
        if self._current_stream:
            self._current_stream.close()
            self._current_stream = None
        self._current_date = None
