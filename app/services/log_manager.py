"""
日志管理服务

统一负责平台日志的：
1. 按日切分保存（TimedRotatingFileHandler，每天午夜滚动）
2. 自动删除 30 天以前的历史日志
3. 为微应用生成"按日"日志文件路径
4. 提供可被调度器周期调用的过期日志清理函数

设计说明
--------
- 平台主日志 ``platform.log`` 使用标准库的按日滚动处理器，滚动后历史文件名
  形如 ``platform.log.2026-07-25``；``backup_count`` 控制仅保留最近 N 天。
- 微应用子进程日志由 sandbox 直接以文件追加方式写入，命名为
  ``<app_id>.<YYYY-MM-DD>.log``，天然实现"按日保存"；过期文件由
  :func:`cleanup_old_logs` 统一清理。
- CentOS 7 / Python 3.10 兼容：仅使用标准库 ``logging.handlers``，无第三方依赖。
"""
import datetime
import logging
import logging.handlers
import os
import re
import sys
from typing import List

# 默认日志保留天数（超过则删除）
DEFAULT_RETENTION_DAYS = 30
# 平台主日志文件名
PLATFORM_LOG_NAME = "platform.log"

# 匹配"按日"命名或滚动后的历史日志：
#   platform.log.2026-07-25            （TimedRotatingFileHandler 滚动产物）
#   myapp.2026-07-25.log               （微应用按日日志）
#   myapp.2026-07-25.log.1             （极端并发下的序号后缀，兜底）
_DATE_IN_NAME = re.compile(r"(\d{4})-(\d{2})-(\d{2})")

_logging_configured = False


def daily_suffix(when: datetime.datetime = None) -> str:
    """返回用于日志文件名的日期后缀，如 ``2026-07-26``。"""
    # 说明：此处使用本地时间（部署机通常已设为 Asia/Shanghai），
    # 以便日志文件名与运维人员的"自然日"认知一致。
    if when is None:
        when = datetime.datetime.now()
    return when.strftime("%Y-%m-%d")


def app_log_path(logs_dir: str, app_id: str, when: datetime.datetime = None) -> str:
    """返回某个微应用当天的日志文件绝对路径：``<app_id>.<YYYY-MM-DD>.log``。"""
    return os.path.join(logs_dir, f"{app_id}.{daily_suffix(when)}.log")


def setup_logging(logs_dir: str, level: int = logging.INFO,
                  retention_days: int = DEFAULT_RETENTION_DAYS) -> logging.Logger:
    """
    配置全局日志：控制台输出 + 平台日志按日滚动（保留 ``retention_days`` 天）。

    可安全重复调用（幂等）：重复调用不会叠加处理器。
    """
    global _logging_configured

    os.makedirs(logs_dir, exist_ok=True)
    platform_log = os.path.join(logs_dir, PLATFORM_LOG_NAME)

    root = logging.getLogger()
    root.setLevel(level)

    if _logging_configured:
        return logging.getLogger("microcapsule")

    fmt = logging.Formatter("[%(asctime)s] %(levelname)s %(name)s: %(message)s")

    # 控制台
    stream_handler = logging.StreamHandler(sys.stdout)
    stream_handler.setFormatter(fmt)
    root.addHandler(stream_handler)

    # 平台日志：每天午夜滚动，仅保留最近 retention_days 天
    file_handler = logging.handlers.TimedRotatingFileHandler(
        platform_log,
        when="midnight",
        interval=1,
        backupCount=retention_days,
        encoding="utf-8",
        utc=False,
    )
    # 滚动历史文件后缀形如 .2026-07-25，便于人工识别与清理匹配
    file_handler.suffix = "%Y-%m-%d"
    file_handler.setFormatter(fmt)
    root.addHandler(file_handler)

    _logging_configured = True
    return logging.getLogger("microcapsule")


def _file_is_expired(path: str, cutoff: datetime.datetime) -> bool:
    """判断日志文件是否过期：优先用文件名中的日期，回退到 mtime。"""
    name = os.path.basename(path)
    m = _DATE_IN_NAME.search(name)
    if m:
        try:
            file_date = datetime.datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            return file_date < cutoff
        except ValueError:
            pass
    # 文件名无日期（如仍在写入的当日文件 platform.log），用修改时间兜底
    try:
        mtime = datetime.datetime.fromtimestamp(os.path.getmtime(path))
        return mtime < cutoff
    except OSError:
        return False


def cleanup_old_logs(logs_dir: str, retention_days: int = DEFAULT_RETENTION_DAYS) -> List[str]:
    """
    删除 ``logs_dir`` 中 ``retention_days`` 天以前的日志文件。

    覆盖：
      - 平台滚动历史 ``platform.log.YYYY-MM-DD``
      - 微应用按日日志 ``<app_id>.YYYY-MM-DD.log``
      - 任何 mtime 超过阈值的 ``*.log`` 文件

    不会删除仍在写入的"当日"文件（其日期即今天或 mtime 为今天）。

    返回被删除的文件路径列表。
    """
    removed: List[str] = []
    if not os.path.isdir(logs_dir):
        return removed

    # cutoff 为"今天减去保留天数"的零点；早于该日期的文件删除
    today = datetime.datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    cutoff = today - datetime.timedelta(days=retention_days)

    for entry in os.listdir(logs_dir):
        path = os.path.join(logs_dir, entry)
        if not os.path.isfile(path):
            continue
        # 只处理日志类文件
        if not (entry.endswith(".log") or _DATE_IN_NAME.search(entry)):
            continue
        # 永不删除仍在写入的主日志当前文件
        if entry == PLATFORM_LOG_NAME:
            continue
        try:
            if _file_is_expired(path, cutoff):
                os.remove(path)
                removed.append(path)
        except OSError:
            # 文件被占用或权限不足时跳过，下次再试
            continue

    return removed
