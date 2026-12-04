"""
静态代码安全扫描器

对微应用源码进行 AST 静态扫描，检测危险调用。
扫描结果按四级风险分级：INFO / LOW / MEDIUM / HIGH。
"""
import ast
import os
import re
from typing import List, Tuple


# ---- 风险等级 ----

class Severity:
    INFO = "INFO"      # 信息提示（如导入敏感模块），不阻断
    LOW = "LOW"        # 低风险（如 shutil.move）
    MEDIUM = "MEDIUM"  # 中风险（如 subprocess 创建子进程）
    HIGH = "HIGH"      # 高风险（如 os.system、eval、rm -rf）— 上传时阻断


# 危险调用模式（AST 节点名称 → (风险描述, 风险等级)）
DANGEROUS_CALLS = {
    # 高危：可执行任意代码或命令
    "os.system":   ("执行任意 shell 命令（os.system）", Severity.HIGH),
    "os.popen":    ("执行 shell 命令并捕获输出（os.popen）", Severity.HIGH),
    "eval":        ("动态执行代码（eval）", Severity.HIGH),
    "exec":        ("动态执行代码（exec）", Severity.HIGH),
    "compile":     ("编译任意代码（compile）", Severity.MEDIUM),
    "__import__":  ("动态导入模块（__import__）", Severity.MEDIUM),

    # 中危：子进程
    "subprocess.call":   ("调用子进程（subprocess.call）", Severity.MEDIUM),
    "subprocess.Popen":  ("创建子进程（subprocess.Popen）", Severity.MEDIUM),
    "subprocess.run":    ("运行子进程（subprocess.run）", Severity.MEDIUM),
    "subprocess.check_output": ("运行子进程并捕获输出", Severity.MEDIUM),
    "subprocess.check_call":   ("运行子进程（subprocess.check_call）", Severity.MEDIUM),

    # 低危：文件删除/移动
    "shutil.rmtree": ("递归删除目录树（shutil.rmtree）", Severity.LOW),
    "shutil.move":   ("移动文件/目录（shutil.move）", Severity.LOW),
    "os.remove":     ("删除文件（os.remove）", Severity.LOW),
    "os.unlink":     ("删除文件（os.unlink）", Severity.LOW),
    "os.rmdir":      ("删除目录（os.rmdir）", Severity.LOW),
}

# 危险模块导入 → 信息级提示（不阻断）
DANGEROUS_IMPORTS = {"os", "subprocess", "shutil"}

# 高危字符串模式（正则）→ 全部 HIGH
DANGEROUS_PATTERNS = [
    (r"rm\s+[-][rfRF]+\s+/", "危险：尝试递归删除根目录", Severity.HIGH),
    (r"chmod\s+[-]?\s*777", "危险：设置 777 权限", Severity.HIGH),
    (r"mkfs\.", "危险：格式化文件系统", Severity.HIGH),
    (r">\s*/dev/(sd|nvme|vd)", "危险：写入块设备", Severity.HIGH),
    (r"dd\s+if=.*\s+of=/dev/", "危险：使用 dd 写入块设备", Severity.HIGH),
]


def scan_file(filepath: str) -> List[Tuple[int, str, str, str]]:
    """
    扫描单个 Python 文件的安全风险

    Returns:
        List of (line_number, risk_description, code_snippet, severity)
    """
    findings: List[Tuple[int, str, str, str]] = []

    try:
        with open(filepath, "r", encoding="utf-8", errors="replace") as f:
            source = f.read()
    except IOError:
        return [(0, "无法读取文件", filepath, Severity.HIGH)]

    lines = source.split("\n")

    # ---- AST 扫描 ----
    try:
        tree = ast.parse(source, filename=filepath)
        for node in ast.walk(tree):
            # 检测函数调用
            if isinstance(node, ast.Call):
                call_name = _get_call_name(node)
                if call_name in DANGEROUS_CALLS:
                    line_num = getattr(node, "lineno", 0)
                    snippet = lines[line_num - 1].strip() if 0 < line_num <= len(lines) else ""
                    desc, sev = DANGEROUS_CALLS[call_name]
                    findings.append((line_num, desc, snippet, sev))

            # 检测 import 危险模块（仅信息级提示，不阻断）
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                for alias in node.names:
                    if alias.name in DANGEROUS_IMPORTS:
                        line_num = getattr(node, "lineno", 0)
                        snippet = lines[line_num - 1].strip() if 0 < line_num <= len(lines) else ""
                        findings.append(
                            (line_num, f"导入敏感模块: {alias.name}", snippet, Severity.INFO)
                        )
    except SyntaxError:
        findings.append((0, "Python 语法错误，无法完成 AST 扫描", "", Severity.LOW))

    # ---- 正则模式扫描 ----
    for i, line in enumerate(lines, 1):
        for pattern, desc, sev in DANGEROUS_PATTERNS:
            if re.search(pattern, line):
                findings.append((i, desc, line.strip(), sev))

    return findings


def _get_call_name(node: ast.Call) -> str:
    """从 AST Call 节点提取完整调用名（如 os.system）"""
    if isinstance(node.func, ast.Attribute):
        parts = []
        n = node.func
        while isinstance(n, ast.Attribute):
            parts.append(n.attr)
            n = n.value
        if isinstance(n, ast.Name):
            parts.append(n.id)
        elif isinstance(n, ast.Call):
            # 链式调用，简化处理
            return ""
        return ".".join(reversed(parts))
    elif isinstance(node.func, ast.Name):
        return node.func.id
    return ""


def scan_directory(app_dir: str) -> List[dict]:
    """
    扫描整个微应用目录

    Returns:
        List of dict: {file, line, risk, snippet, severity}
    """
    all_findings = []
    for root, dirs, files in os.walk(app_dir):
        # 跳过 venv / 缓存目录
        dirs[:] = [d for d in dirs if d not in ("venv", "__pycache__", ".git", "env", ".venv")]
        for f in files:
            if f.endswith(".py"):
                filepath = os.path.join(root, f)
                rel_path = os.path.relpath(filepath, app_dir)
                findings = scan_file(filepath)
                for line, risk, snippet, sev in findings:
                    all_findings.append({
                        "file": rel_path,
                        "line": line,
                        "risk": risk,
                        "snippet": snippet,
                        "severity": sev,
                    })
    return all_findings
