"""
平台版本号

版本来源优先级：
1. backend/VERSION 文件（部署与升级时以此为准，升级包会覆盖该文件）
2. 回退默认值

单独放在本模块，便于升级流程读取/比较版本，且避免循环依赖。
"""
import os

_DEFAULT_VERSION = "1.1.0"


def _read_version() -> str:
    version_file = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "VERSION"
    )
    try:
        with open(version_file, "r", encoding="utf-8") as f:
            v = f.read().strip()
            if v:
                return v
    except OSError:
        pass
    return _DEFAULT_VERSION


__version__ = _read_version()


def get_version() -> str:
    """返回当前平台版本（每次调用重新读取 VERSION 文件，便于升级后热读取）。"""
    return _read_version()
