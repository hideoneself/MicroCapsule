"""API 通用辅助函数"""

import os


def clamp_page(page, page_size, max_size: int = 100):
    """分页参数钳制：page >= 1，1 <= page_size <= max_size"""
    try:
        page = int(page)
    except (TypeError, ValueError):
        page = 1
    try:
        page_size = int(page_size)
    except (TypeError, ValueError):
        page_size = 20
    return max(1, page), min(max(1, page_size), max_size)


def is_within(base_dir: str, target: str) -> bool:
    """判断 target 是否位于 base_dir 内（含自身）"""
    base = os.path.abspath(base_dir)
    target = os.path.abspath(target)
    return target == base or target.startswith(base + os.sep)


def safe_archive_name(name: str):
    """清洗归档成员名；不安全的（绝对路径/穿越/盘符）返回 None"""
    norm = name.replace("\\", "/")
    if norm.startswith("/"):
        return None
    if ":" in norm.split("/")[0]:
        return None
    if ".." in norm.split("/"):
        return None
    return norm


def filter_tar_members(members):
    """过滤 tar 成员：跳过不安全路径与本地 config.ini"""
    for member in members:
        safe = safe_archive_name(member.name)
        if safe is None:
            continue
        if safe == "config.ini" or safe.endswith("/config.ini"):
            continue
        member.name = safe
        yield member


def filter_zip_names(names):
    """过滤 zip 成员名：跳过不安全路径与本地 config.ini"""
    for name in names:
        safe = safe_archive_name(name)
        if safe is None:
            continue
        if safe == "config.ini" or safe.endswith("/config.ini"):
            continue
        yield safe


INTERNAL_COOKIE_PREFIX = "microcapsule_token="


def strip_internal_cookie(cookie_header: str) -> str:
    """
    从 Cookie 头中剔除平台内部 cookie（microcapsule_token 是用户平台令牌，
    不能透传给微应用；应用自己的 cookie 保留）。
    """
    if not cookie_header:
        return ""
    parts = [
        c.strip()
        for c in cookie_header.split(";")
        if not c.strip().lower().startswith(INTERNAL_COOKIE_PREFIX)
    ]
    return "; ".join(parts)
