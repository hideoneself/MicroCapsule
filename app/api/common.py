"""API 通用辅助函数"""

import os


def _parse_proc_statm(content: str) -> int:
    """解析 /proc/<pid>/statm 文本，返回 RSS KB；格式异常返回 0"""
    try:
        parts = content.split()
        if len(parts) < 2:
            return 0
        resident_pages = int(parts[1])
        return resident_pages * os.sysconf("SC_PAGE_SIZE") // 1024
    except (ValueError, OSError):
        return 0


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
    """
    过滤 tar 成员：跳过不安全路径、本地 config.ini，以及符号链接/硬链接/特殊文件。

    仅清洗成员名无法防止符号链接逃逸：恶意归档可用一个指向 PROJECT_ROOT 之外的
    符号链接成员 + 后续写穿该链接的常规成员，把文件写到项目目录外。因此必须
    在解压前剔除 symlink/hardlink/设备/FIFO 等特殊成员。
    """
    for member in members:
        if member.issym() or member.islnk() or member.isdev() or member.isfifo():
            continue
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
        if not c.strip().lower().startswith((INTERNAL_COOKIE_PREFIX, "mc_app_"))
    ]
    return "; ".join(parts)


def walk_project_entries(root_dir: str, skip_names: set, arcname: str = ""):
    """
    递归遍历项目目录，跳过缓存/运行时数据/隐藏文件/构建产物。

    Returns:
        [(arcname, 绝对路径), ...]，目录与文件都在其中（目录条目供非递归归档使用）。
    """
    out = []
    try:
        names = sorted(os.listdir(root_dir))
    except OSError:
        return out
    for name in names:
        if name in skip_names or name.startswith("."):
            continue
        full = os.path.join(root_dir, name)
        entry_arc = f"{arcname}/{name}" if arcname else name
        if os.path.isdir(full):
            out.append((entry_arc, full))
            out.extend(walk_project_entries(full, skip_names, entry_arc))
        elif not name.endswith((".pyc", ".pyo")):
            out.append((entry_arc, full))
    return out
