"""
微应用沙箱执行引擎

提供进程级隔离的微应用运行环境，支持：
- ZIP 解压与结构校验
- venv 虚拟环境克隆
- 离线 Wheel 依赖安装（--no-index --find-links）
- 独立子进程调度与 PID 管理
- 实时 stdout/stderr 日志捕获（带批量写入优化）
- 内存资源限制（OOM 保护）
"""
import collections
import datetime
import json
import os
import platform
import re
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from pathlib import Path
from typing import Optional

from sqlalchemy.orm import Session

import logging

from app.config import settings
from app.database import utcnow
from app.models.app import MicroApp, AppLog

logger = logging.getLogger(__name__)

# 默认端口起始值
PORT_BASE = 5000
# 端口分配尝试上限
PORT_MAX_ATTEMPTS = 100
# app_id 规范：1-64 位字母/数字/下划线/连字符，首字符不能是符号
APP_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")

# ZIP 解压安全限制（防 zip 炸弹）
MAX_ZIP_UNCOMPRESSED_BYTES = 512 * 1024 * 1024  # 解压后总大小上限 512MB
MAX_ZIP_FILE_COUNT = 5000                        # 包内文件数上限
MAX_ZIP_COMPRESS_RATIO = 1000                    # 单文件压缩比上限

# ---- seccomp 拦截（x86_64 系统调用号） ----
# 仅拦截微应用正常业务绝不需要的危险调用；过滤在子进程 exec 前由 setpriv 加载。
SECCOMP_BLOCKED_X86_64 = {
    101,   # ptrace
    155,   # pivot_root
    161,   # chroot
    163,   # acct
    165,   # mount
    166,   # umount2
    167,   # swapon
    168,   # swapoff
    169,   # reboot
    170,   # sethostname
    171,   # setdomainname
    175,   # init_module
    176,   # delete_module
    246,   # kexec_load
    248,   # add_key
    249,   # request_key
    250,   # keyctl
    272,   # unshare
    298,   # perf_event_open
    303,   # name_to_handle_at
    304,   # open_by_handle_at
    308,   # setns
    310,   # process_vm_readv
    311,   # process_vm_writev
    313,   # finit_module
    320,   # kexec_file_load
    321,   # bpf
    323,   # userfaultfd
}
SECCOMP_RET_ALLOW = 0x7FFF0000
SECCOMP_RET_KILL_PROCESS = 0x80000000

# 应用启动互斥（防止同一应用被并发启动，如调度器与 API 同时触发）
_start_lock = threading.Lock()
_starting_app_ids = set()
# 端口分配互斥（防止两个不同应用并发启动时分配到同一端口）
_port_alloc_lock = threading.Lock()


def is_app_starting(app_id: str) -> bool:
    """应用是否正在启动中"""
    with _start_lock:
        return app_id in _starting_app_ids


def _begin_start(app_id: str) -> bool:
    """尝试占用启动锁，成功返回 True，失败（已在启动）返回 False"""
    with _start_lock:
        if app_id in _starting_app_ids:
            return False
        _starting_app_ids.add(app_id)
        return True


def _end_start(app_id: str) -> None:
    """释放启动锁"""
    with _start_lock:
        _starting_app_ids.discard(app_id)


def check_zip_limits(
    infos,
    max_uncompressed: int = MAX_ZIP_UNCOMPRESSED_BYTES,
    max_files: int = MAX_ZIP_FILE_COUNT,
    max_ratio: int = MAX_ZIP_COMPRESS_RATIO,
) -> None:
    """在解压前校验 ZIP 成员，阻止 zip 炸弹（超限抛 SandboxError）"""
    if len(infos) > max_files:
        raise SandboxError(f"ZIP 包内文件数超过上限（{max_files}）")

    total_uncompressed = 0
    for info in infos:
        size = getattr(info, "file_size", 0) or 0
        csize = getattr(info, "compress_size", 0) or 0
        total_uncompressed += size
        if csize > 0 and size > csize * max_ratio:
            fname = getattr(info, "filename", "?")
            raise SandboxError(f"ZIP 压缩比异常，疑似 zip 炸弹: {fname}")

    if total_uncompressed > max_uncompressed:
        raise SandboxError("ZIP 解压后总大小超过限制（512MB）")


# ----------------------------------------------------------------
# 沙箱加固：seccomp / cgroup / 独立用户
# ----------------------------------------------------------------

def build_seccomp_filter(blocked: set) -> bytes:
    """
    生成经典 BPF seccomp 过滤器（默认放行，仅对黑名单系统调用 KILL）。

    指令流: LD W ABS seccomp_data.nr -> 对每个 nr 做 JEQ，命中即 KILL，全部未命中 ALLOW。
    sock_filter 结构: (code:u16, jt:u8, jf:u8, k:u32)，x86_64 小端。
    """
    prog = [struct.pack("<HBB I", 0x20, 0, 0, 0)]  # BPF_LD | BPF_W | BPF_ABS, offset=nr
    for nr in sorted(blocked):
        prog.append(struct.pack("<HBB I", 0x15, 0, 1, nr))           # BPF_JEQ nr → 下一条(KILL)
        prog.append(struct.pack("<HBB I", 0x06, 0, 0, SECCOMP_RET_KILL_PROCESS))
    prog.append(struct.pack("<HBB I", 0x06, 0, 0, SECCOMP_RET_ALLOW))
    return b"".join(prog)


def write_seccomp_filter_file() -> str:
    """将过滤器写入临时文件（644，供 setpriv --seccomp-filter 读取）；非 x86_64 返回空串"""
    if platform.machine() != "x86_64":
        return ""
    try:
        fd, path = tempfile.mkstemp(prefix="mc-seccomp-", suffix=".bpf")
        os.write(fd, build_seccomp_filter(SECCOMP_BLOCKED_X86_64))
        os.close(fd)
        os.chmod(path, 0o644)
        return path
    except OSError:
        return ""


def parse_cgroup_path(content: str):
    """从 /proc/self/cgroup 内容解析 cgroup v2 相对路径（无 v2 行返回 None）"""
    for line in content.splitlines():
        line = line.strip()
        if line.startswith("0::"):
            return line[3:]
    return None


def cgroup_base() -> str:
    """平台所在 cgroup v2 目录（需要 systemd Delegate=yes 才可写子目录）"""
    try:
        with open("/proc/self/cgroup", "r") as f:
            rel = parse_cgroup_path(f.read())
        if rel:
            return os.path.join("/sys/fs/cgroup", rel.lstrip("/"))
    except OSError:
        pass
    return ""


def setup_cgroup(app_id: str, memory_mb: int) -> str:
    """
    为应用创建 cgroup 并写入 memory.max。返回 cgroup 路径；不可用时返回空串。
    需要 systemd 单元含 Delegate=yes 且 cgroup v2。
    """
    base = cgroup_base()
    if not base:
        return ""
    cg = os.path.join(base, "apps", app_id)
    try:
        os.makedirs(cg, exist_ok=True)
    except OSError:
        return ""
    try:
        mem_bytes = max(int(memory_mb or 2048), 64) * 1024 * 1024
        with open(os.path.join(cg, "memory.max"), "w") as f:
            f.write(str(mem_bytes))
    except OSError:
        return ""
    try:
        with open(os.path.join(cg, "memory.swap.max"), "w") as f:
            f.write("0")
    except OSError:
        pass
    return cg


def move_pid_to_cgroup(cg: str, pid: int) -> bool:
    """将进程移入 cgroup（尽力而为）"""
    if not cg:
        return False
    try:
        with open(os.path.join(cg, "cgroup.procs"), "w") as f:
            f.write(str(pid))
        return True
    except (OSError, AttributeError):
        return False


def resolve_user_gid(username: str):
    """解析沙箱用户的组 ID；不存在返回 None"""
    try:
        import grp
        return grp.getgrnam(username).gr_gid
    except (KeyError, ImportError):
        return None


def apply_app_dir_permissions(root_dir: str, gid: int) -> bool:
    """
    将应用目录改为平台(属主)+沙箱组(组) 可读写执行，跳过符号链接。
    失败返回 False（调用方应降级为平台同用户运行）。
    """
    try:
        os.chmod(root_dir, 0o775)
        os.chgrp(root_dir, gid)
        for root, dirs, files in os.walk(root_dir):
            for d in dirs:
                p = os.path.join(root, d)
                if os.path.islink(p):
                    continue
                os.chmod(p, 0o775)
                os.chgrp(p, gid)
            for f in files:
                p = os.path.join(root, f)
                if os.path.islink(p):
                    continue
                os.chmod(p, 0o664)
                os.chgrp(p, gid)
        return True
    except OSError:
        return False


# setpriv 加固能力缓存：CentOS 7 的 util-linux 2.23 缺少 --no-new-privs / --rlimit /
# --seccomp-filter 等选项，需按能力裁剪命令，否则 setpriv 直接报错退出导致微应用无法启动。
_setpriv_caps_cache: Optional[set] = None


def _setpriv_hardening_caps() -> set:
    """检测 setpriv 支持的加固选项（缓存结果，避免每次启动都执行子进程）"""
    global _setpriv_caps_cache
    if _setpriv_caps_cache is not None:
        return _setpriv_caps_cache
    caps: set = set()
    try:
        p = subprocess.run(["/usr/bin/setpriv", "--help"], capture_output=True, timeout=5)
        text = (p.stdout or b"") + (p.stderr or b"")
        for opt in (b"--no-new-privs", b"--rlimit", b"--seccomp-filter"):
            if opt in text:
                caps.add(opt.decode())
    except Exception:
        pass
    _setpriv_caps_cache = caps
    return caps


def build_run_command(
    python_path: str,
    main_py: str,
    cpu_limit_s: int,
    seccomp_file: str = "",
    sandbox_user: str = "",
    caps: Optional[set] = None,
) -> list:
    """
    构建加固后的启动命令：
      [sudo -n -u <user> --] setpriv [--no-new-privs] [--rlimit=cpu=N:N] [--seccomp-filter=f] python main.py

    caps 为 setpriv 支持的选项集合；传 None 时默认假定支持全部选项（测试/现代系统）。
    老版本 setpriv（如 CentOS 7）缺失的选项会被自动跳过。
    """
    if caps is None:
        caps = {"--no-new-privs", "--rlimit", "--seccomp-filter"}
    cmd = []
    if sandbox_user:
        cmd += [
            "sudo", "-n", "-u", sandbox_user,
            "--preserve-env=APP_PORT,APP_HOST", "--",
        ]
    cmd += ["/usr/bin/setpriv"]
    if "--no-new-privs" in caps:
        cmd += ["--no-new-privs"]
    if cpu_limit_s and cpu_limit_s > 0 and "--rlimit" in caps:
        cmd.append(f"--rlimit=cpu={int(cpu_limit_s)}:{int(cpu_limit_s)}")
    if seccomp_file and "--seccomp-filter" in caps:
        cmd.append(f"--seccomp-filter={seccomp_file}")
    cmd += [python_path, main_py]
    return cmd


def build_bwrap_command(
    python_path: str,
    main_py: str,
    app_dir: str,
    app_id: str,
    cpu_limit_s: int,
    share_net: bool = True,
) -> list:
    """
    构建 rootless bubblewrap 容器启动命令（文件系统/用户/PID 命名空间隔离）。

    - --unshare-all：用户/挂载/PID/IPC/UTS 隔离；share_net=True 时 --share-net 保留宿主网络
      （平台代理经 127.0.0.1 访问，但应用也获得宿主全量网络访问，可由配置关闭）
    - --die-with-parent：bwrap 退出时容器内进程随之终止
    - 平台根目录以 tmpfs 覆盖（仅重新挂载本应用目录），config.ini / data / 其他应用对应用不可见
    - /usr /lib /lib64 /etc /var /sys 只读绑定，应用无法篡改系统文件
    - cgroup 由平台侧继续施加内存限制；CPU 时间由 RLIMIT_CPU 限制
    """
    apps_dir = os.path.normpath(settings.apps_dir)
    platform_root = os.path.dirname(apps_dir) or "/"
    app_path = os.path.join(apps_dir, app_id)
    # 防止 apps_dir 直接配置在根下时把整个 / 覆盖成 tmpfs
    hide_root = platform_root if platform_root != "/" else ""

    cmd = [
        "/usr/bin/bwrap",
        "--unshare-all",
    ]
    if share_net:
        cmd += ["--share-net"]
    cmd += ["--die-with-parent", "--new-session",
        "--ro-bind-try", "/usr", "/usr",
        "--ro-bind-try", "/lib", "/lib",
        "--ro-bind-try", "/lib64", "/lib64",
        "--ro-bind-try", "/etc", "/etc",
        "--ro-bind-try", "/var", "/var",
        "--ro-bind-try", "/sys", "/sys",
        "--proc", "/proc",
        "--dev", "/dev",
        "--tmpfs", "/tmp",
        "--tmpfs", "/run",
    ]
    if hide_root:
        cmd += ["--tmpfs", hide_root]  # 隐藏平台数据目录
    # 若 data/logs/uploads 配置在平台根目录之外，也一并隐藏
    for extra_dir in (settings.data_dir, settings.logs_dir, settings.uploads_dir):
        e = os.path.normpath(extra_dir or "")
        if not e or e == "/" or e == app_path:
            continue
        if hide_root and (e == hide_root or e.startswith(hide_root + os.sep)):
            continue  # 已被 hide_root 的 tmpfs 覆盖
        cmd += ["--tmpfs", e]
    cmd += [
        "--bind", app_dir, app_path,   # 仅暴露本应用目录（原路径，保证绝对路径兼容）
        "--bind", app_dir, "/app",    # 便捷路径
        "--chdir", app_path,
    ]
    if cpu_limit_s and cpu_limit_s > 0:
        cmd.append(f"--rlimit=cpu={int(cpu_limit_s)}:{int(cpu_limit_s)}")
    cmd += [python_path, main_py]
    return cmd


class SandboxError(Exception):
    """沙箱操作异常"""
    pass


# ----------------------------------------------------------------
# 端口分配
# ----------------------------------------------------------------

def allocate_port(db: Session, app_id: str) -> int:
    """
    为微应用分配一个可用的访问端口。

    策略：
    1. 查询数据库中所有已使用（port > 0）的端口
    2. 从 PORT_BASE 开始递增，找到第一个不被数据库占用且系统可用的端口
    """
    from sqlalchemy import func
    used_ports = set(
        db.query(MicroApp.port)
        .filter(MicroApp.port > 0)
        .distinct()
        .all()
    )
    used_ports = {p[0] for p in used_ports}

    for offset in range(PORT_MAX_ATTEMPTS):
        port = PORT_BASE + offset
        if port in used_ports:
            continue
        # 实际检测端口是否被系统占用
        if _is_port_available(port):
            return port

    raise SandboxError(f"无法分配可用端口（已尝试 {PORT_MAX_ATTEMPTS} 次）")


def _is_port_available(port: int) -> bool:
    """检测端口是否可被绑定（TCP）"""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind(("0.0.0.0", port))
            s.close()
            return True
    except OSError:
        return False


class MicroAppSandbox:
    """微应用沙箱管理器"""

    def __init__(self, app: MicroApp, db: Session):
        self.app = app
        self.db = db
        self.app_dir = os.path.normpath(
            os.path.join(settings.apps_dir, app.app_id)
        )
        self.venv_dir = os.path.join(self.app_dir, "venv")
        self.log_file = os.path.join(
            settings.logs_dir, f"{app.app_id}.{datetime.datetime.now().strftime('%Y-%m-%d')}.log"
        )
        self._process: Optional[subprocess.Popen] = None
        self._stop_event = threading.Event()
        self._cgroup_path = ""
        self._run_cmd: list = []
        self._seccomp_file = ""
        # 日志文件句柄（复用，避免每行 open/close）
        self._log_lock = threading.Lock()
        self._log_fp = None
        self._log_fp_date = ""
        self._log_bytes = 0
        # 日志缓冲队列：[(log_type, message), ...]
        self._log_buffer = collections.deque(maxlen=500)
        self._buffer_lock = threading.Lock()
        # 日志刷写线程
        self._flush_thread: Optional[threading.Thread] = None
        self._flush_stop = threading.Event()

    # ----------------------------------------------------------------
    # ZIP 包解析与校验
    # ----------------------------------------------------------------

    @staticmethod
    def validate_zip_structure(zip_path: str) -> dict:
        """
        校验 ZIP 包的目录结构是否符合规范。

        必须包含：
        - main.py（含 run() 函数入口）
        - config.json（元数据与资源配置）

        可选：
        - requirements.txt
        - packages/（离线 .whl 依赖池）
        """
        errors = []
        has_main = False
        has_config = False

        try:
            with zipfile.ZipFile(zip_path, "r") as zf:
                infos = zf.infolist()
                check_zip_limits(infos)
                namelist = [i.filename for i in infos]

                # 标准化路径前缀
                for name in namelist:
                    parts = name.replace("\\", "/").split("/")
                    if parts[-1] == "main.py":
                        has_main = True
                    if parts[-1] == "config.json":
                        has_config = True

                if not has_main:
                    errors.append("缺少必需的 main.py 入口文件")
                if not has_config:
                    errors.append("缺少必需的 config.json 配置文件")
                if errors:
                    raise SandboxError("; ".join(errors))

                # 解析 config.json 校验资源配置
                try:
                    cfg_data = zf.read(
                        "config.json" if "config.json" in namelist
                        else [n for n in namelist if n.endswith("/config.json")][0]
                    )
                    config = json.loads(cfg_data)
                except (json.JSONDecodeError, IndexError, KeyError):
                    raise SandboxError("config.json 格式无效或无法读取")
        except zipfile.BadZipFile:
            raise SandboxError("不是有效的 ZIP 文件")

        # 校验 app_id：直接用于文件系统路径与 URL，必须严格限制
        app_id = config.get("app_id")
        if app_id is not None:
            if not isinstance(app_id, str) or not APP_ID_RE.match(app_id):
                raise SandboxError(
                    "config.json 中 app_id 不合法："
                    "仅支持字母/数字/下划线/连字符，长度 1-64 位"
                )

        name = config.get("name")
        if name is not None and (
            not isinstance(name, str) or not name.strip() or len(name) > 128
        ):
            raise SandboxError("config.json 中 name 不合法（应为 1-128 位字符串）")

        version = config.get("version")
        if version is not None and (not isinstance(version, str) or len(version) > 32):
            raise SandboxError("config.json 中 version 不合法（应为 1-32 位字符串）")

        max_memory_mb = config.get("max_memory_mb")
        if max_memory_mb is not None and (
            not isinstance(max_memory_mb, int)
            or isinstance(max_memory_mb, bool)
            or max_memory_mb < 64
            or max_memory_mb > 16384
        ):
            raise SandboxError(
                "config.json 中 max_memory_mb 不合法（应为 64-16384 的整数）"
            )

        max_cpu_time_s = config.get("max_cpu_time_s")
        if max_cpu_time_s is not None and (
            not isinstance(max_cpu_time_s, int)
            or isinstance(max_cpu_time_s, bool)
            or max_cpu_time_s < 10
            or max_cpu_time_s > 86400
        ):
            raise SandboxError(
                "config.json 中 max_cpu_time_s 不合法（应为 10-86400 的整数）"
            )

        return config

    @staticmethod
    def extract_app(zip_path: str, target_dir: str) -> None:
        """解压 ZIP 到目标目录（自动处理 Windows/Unix 路径分隔符混用）"""
        os.makedirs(target_dir, exist_ok=True)
        with zipfile.ZipFile(zip_path, "r") as zf:
            check_zip_limits(zf.infolist())
            for member in zf.infolist():
                # 统一路径分隔符：将反斜杠替换为正斜杠
                sanitized = member.filename.replace("\\", "/")
                # 跳过绝对路径和路径穿越攻击
                if sanitized.startswith("/") or ".." in sanitized.split("/"):
                    continue
                # 设置清洗后的路径
                member.filename = sanitized
                zf.extract(member, target_dir)

    # ----------------------------------------------------------------
    # 虚拟环境管理
    # ----------------------------------------------------------------

    def create_venv(self) -> Optional[str]:
        """为微应用创建隔离的 venv 虚拟环境（支持降级到系统 Python）"""
        if os.path.exists(self.venv_dir):
            shutil.rmtree(self.venv_dir)
        try:
            subprocess.run(
                [sys.executable, "-m", "venv", self.venv_dir],
                check=True, capture_output=True, timeout=60,
            )
        except subprocess.CalledProcessError:
            try:
                logger.warning("venv 创建失败，尝试 EnvBuilder 模式...")
                if os.path.exists(self.venv_dir):
                    shutil.rmtree(self.venv_dir)
                from venv import EnvBuilder
                builder = EnvBuilder(
                    system_site_packages=False,
                    clear=True,
                    symlinks=False,
                    with_pip=True,
                )
                builder.create(self.venv_dir)
            except (SystemExit, subprocess.CalledProcessError):
                logger.warning("venv 完全创建失败，将使用系统 Python 运行应用")
                self.venv_dir = None
        return self.venv_dir

    def install_dependencies(self) -> None:
        """
        离线安装微应用依赖。

        如果存在 requirements.txt 且 packages/ 目录中有 .whl 文件，
        则使用 --no-index --find-links 进行离线安装。
        """
        req_file = os.path.join(self.app_dir, "requirements.txt")
        packages_dir = os.path.join(self.app_dir, "packages")

        if not os.path.exists(req_file):
            return  # 无额外依赖

        # 如果没有 venv（创建失败降级），直接使用系统 Python 的 pip 安装
        if not self.venv_dir:
            self._write_log("system", "无虚拟环境，尝试使用系统 pip 安装依赖")
            pip_cmd = [sys.executable, "-m", "pip", "install", "-r", req_file]
            if os.path.exists(packages_dir):
                self._write_log("system", f"使用离线包目录: {packages_dir}")
                pip_cmd.extend(["--no-index", "--find-links", packages_dir])
            try:
                cmd_str = " ".join(pip_cmd)
                self._write_log("system", f"执行: {cmd_str}")
                result = subprocess.run(pip_cmd, capture_output=True, timeout=120)
                if result.returncode == 0:
                    self._write_log("system", "系统 pip 安装依赖成功")
                else:
                    err = (result.stderr or b"").decode("utf-8", errors="replace")[-300:]
                    self._write_log("system", f"系统 pip 安装失败: {err}")
            except Exception as e:
                self._write_log("system", f"系统 pip 安装异常: {e}")
            return

        pip_path = os.path.join(self.venv_dir, "bin", "pip")
        if os.name == "nt":  # Windows 兼容
            pip_path = os.path.join(self.venv_dir, "Scripts", "pip.exe")

        if not os.path.exists(pip_path):
            logger.warning("pip 未找到，跳过依赖安装")
            return

        cmd = [pip_path, "install"]

        if os.path.exists(packages_dir):
            whl_files = list(Path(packages_dir).glob("*.whl"))
            if whl_files:
                cmd.extend(["--no-index", "--find-links", packages_dir])

        cmd.extend(["-r", req_file])

        result = subprocess.run(
            cmd, capture_output=True, text=True, timeout=300
        )
        if result.returncode != 0:
            error_msg = result.stderr[-500:] if result.stderr else "未知错误"
            self._write_log("system", f"依赖安装失败: {error_msg}")
            raise SandboxError(f"依赖安装失败: {error_msg}")

        self._write_log("system", "依赖安装完成")

    # ----------------------------------------------------------------
    # 子进程执行与生命周期
    # ----------------------------------------------------------------

    def write_runtime_config(self):
        """将运行时配置写入微应用目录，供运行时读取"""
        config_path = os.path.join(self.app_dir, "runtime_config.json")
        try:
            config = json.loads(self.app.runtime_config or "{}")
            with open(config_path, "w", encoding="utf-8") as f:
                json.dump(config, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        # 写入 .env 文件（供微应用读取）
        env_path = os.path.join(self.app_dir, ".env")
        try:
            env_content = self.app.runtime_env or ""
            if env_content:
                with open(env_path, "w", encoding="utf-8") as f:
                    f.write(env_content + "\n")
        except Exception:
            pass

    def start(self) -> int:
        """
        启动微应用（独立子进程）

        返回 PID，并在独立线程中捕获 stdout/stderr。
        """
        main_py = os.path.join(self.app_dir, "main.py")
        if not os.path.exists(main_py):
            raise SandboxError(f"main.py 不存在于 {self.app_dir}")

        python_path = os.path.join(self.venv_dir, "bin", "python")
        if os.name == "nt":
            python_path = os.path.join(self.venv_dir, "Scripts", "python.exe")

        if not os.path.exists(python_path):
            python_path = sys.executable  # 降级使用系统 Python

        # ---- 沙箱加固：容器 / 资源限制 / 独立用户 / seccomp ----
        run_user = ""
        memory_mb = self.app.max_memory_mb or settings.default_max_memory_mb
        cpu_limit_s = self.app.max_cpu_time_s or settings.default_max_cpu_time_s

        # cgroup v2 内存限制（需 systemd 单元 Delegate=yes；不可用则自动降级）
        cgroup_path = setup_cgroup(self.app.app_id, memory_mb)
        self._cgroup_path = cgroup_path
        if not cgroup_path:
            logger.warning(
                f"cgroup 不可用，应用 {self.app.app_id} 的内存限制未强制"
                "（请确认 systemd 单元含 Delegate=yes）"
            )

        # 容器沙箱模式（rootless bubblewrap）：文件系统/用户/PID 命名空间隔离
        sandbox_mode = "plain"
        if settings.container_runtime == "bwrap":
            if shutil.which("bwrap"):
                sandbox_mode = "bwrap"
            else:
                logger.warning(
                    f"bubblewrap (bwrap) 未安装，应用 {self.app.app_id} 降级为进程级沙箱"
                )

        if sandbox_mode == "bwrap":
            logger.info(f"应用 {self.app.app_id} 使用容器沙箱（bwrap）运行")
            # bwrap 用户命名空间映射后无需 chgrp；运行时配置仍收紧权限
            for fname in ("runtime_config.json", ".env"):
                fp = os.path.join(self.app_dir, fname)
                if os.path.exists(fp):
                    try:
                        os.chmod(fp, 0o600)
                    except (OSError, AttributeError):
                        pass
        else:
            # 独立用户隔离依赖 cgroup：stop 时通过 cgroup.kill 终止整棵子进程树，
            # 否则 sudo 子进程无法由非 root 平台用户可靠终止。
            run_user = (settings.sandbox_user or "").strip() or ""
            if run_user and not cgroup_path:
                logger.warning(
                    f"沙箱用户隔离要求 cgroup 可用，应用 {self.app.app_id} 降级为平台同用户运行"
                )
                run_user = ""

            if run_user:
                gid = resolve_user_gid(run_user)
                if gid is None:
                    logger.warning(f"沙箱用户 {run_user} 不存在，降级为平台同用户运行")
                    run_user = ""
                elif not apply_app_dir_permissions(self.app_dir, gid):
                    logger.warning(
                        "应用目录权限调整失败（平台用户可能不在沙箱用户组），"
                        "降级为平台同用户运行"
                    )
                    run_user = ""
                else:
                    if self.venv_dir and os.path.isdir(self.venv_dir):
                        apply_app_dir_permissions(self.venv_dir, gid)
                    # 运行时配置改为属主可写、沙箱组可读
                    for fname in ("runtime_config.json", ".env"):
                        fp = os.path.join(self.app_dir, fname)
                        if os.path.exists(fp):
                            try:
                                os.chmod(fp, 0o640)
                                os.chgrp(fp, gid)
                            except (OSError, AttributeError):
                                pass
            else:
                # 平台同用户模式：收紧运行时配置权限（内含密钥）
                for fname in ("runtime_config.json", ".env"):
                    fp = os.path.join(self.app_dir, fname)
                    if os.path.exists(fp):
                        try:
                            os.chmod(fp, 0o600)
                        except (OSError, AttributeError):
                            pass

        seccomp_file = ""
        # bwrap 已提供用户/挂载命名空间隔离，不再叠加 seccomp
        if settings.seccomp_enabled and sandbox_mode != "bwrap":
            seccomp_file = write_seccomp_filter_file()
            if not seccomp_file:
                logger.warning("seccomp 过滤未启用（非 x86_64 或生成失败）")
        self._seccomp_file = seccomp_file

        # 检测 setpriv 能力：老版本（CentOS 7 util-linux 2.23）缺少加固选项，需裁剪
        setpriv_caps = _setpriv_hardening_caps()

        if sandbox_mode == "bwrap":
            cmd = build_bwrap_command(
                python_path=python_path,
                main_py=main_py,
                app_dir=self.app_dir,
                app_id=self.app.app_id,
                cpu_limit_s=cpu_limit_s,
                share_net=settings.container_share_net,
            )
        else:
            cmd = build_run_command(
                python_path=python_path,
                main_py=main_py,
                cpu_limit_s=cpu_limit_s,
                seccomp_file=seccomp_file,
                sandbox_user=run_user,
                caps=setpriv_caps,
            )
        self._run_cmd = cmd
        logger.info(f"沙箱启动命令: {' '.join(cmd)}")

        def _spawn(spawn_cmd):
            return subprocess.Popen(
                spawn_cmd,
                cwd=self.app_dir,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                stdin=subprocess.DEVNULL,
                env={**os.environ, "APP_PORT": str(self.app.port or 5000), "APP_HOST": "0.0.0.0"},
            )

        try:
            self._process = _spawn(cmd)
        except FileNotFoundError:
            fallback_cmd = None
            if sandbox_mode == "bwrap":
                logger.warning("bwrap 执行失败，降级为进程级沙箱")
                fallback_cmd = build_run_command(
                    python_path=python_path,
                    main_py=main_py,
                    cpu_limit_s=cpu_limit_s,
                    seccomp_file="",
                    sandbox_user="",
                    caps=setpriv_caps,
                )
            elif run_user:
                logger.warning("sudo/setpriv 不可用，降级为平台同用户运行")
                fallback_cmd = build_run_command(
                    python_path=python_path,
                    main_py=main_py,
                    cpu_limit_s=cpu_limit_s,
                    seccomp_file=seccomp_file,
                    sandbox_user="",
                    caps=setpriv_caps,
                )
            if fallback_cmd:
                self._run_cmd = fallback_cmd
                self._process = _spawn(fallback_cmd)
            else:
                raise

        # 移入 cgroup（独立用户模式下 stop 依赖 cgroup.kill，必须成功）
        if cgroup_path:
            if not move_pid_to_cgroup(cgroup_path, self._process.pid):
                if run_user:
                    try:
                        self._process.kill()
                        self._process.wait(timeout=5)
                    except Exception:
                        pass
                    self._cleanup_cgroup()
                    raise SandboxError("无法将应用进程移入 cgroup，已中止启动")
                logger.warning(f"应用 {self.app.app_id} 未能移入 cgroup，内存限制可能未生效")

        # 启动日志捕获线程
        self._stop_event.clear()
        threading.Thread(
            target=self._capture_output,
            args=(self._process.stdout, "stdout"),
            daemon=True,
        ).start()
        threading.Thread(
            target=self._capture_output,
            args=(self._process.stderr, "stderr"),
            daemon=True,
        ).start()

        # 进程退出监控：崩溃/正常退出时同步数据库状态，避免永久"running"
        threading.Thread(
            target=self._watch_process,
            daemon=True,
        ).start()

        # 启动日志批量刷写线程
        self._flush_stop.clear()
        self._flush_thread = threading.Thread(
            target=self._flush_log_buffer,
            daemon=True,
        )
        self._flush_thread.start()

        # 更新数据库
        self.app.pid = self._process.pid
        self.app.status = "running"
        self.db.commit()

        import platform
        self._write_log("system", f"应用已启动")
        self._write_log("system", f"  PID: {self._process.pid}")
        self._write_log("system", f"  Python: {platform.python_version()}")
        self._write_log("system", f"  目录: {self.app_dir}")
        self._write_log("system", f"  主文件: {main_py}")
        self._write_log("system", f"  进程状态: 运行中")
        self._write_log("system", f"  访问地址: http://<IP>:{self.app.port}")
        self._write_log("system", f"  端口: {self.app.port}")

        return self._process.pid

    def stop(self) -> None:
        """停止微应用进程"""
        # 停止日志刷写线程
        self._flush_stop.set()
        # 停止前刷写剩余日志
        self._flush_buffer_to_db()

        if self._process and self._process.poll() is None:
            # 先 SIGTERM 优雅停止
            if os.name == "nt":
                self._process.terminate()
            else:
                os.kill(self._process.pid, signal.SIGTERM)

            try:
                self._process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                # 超时后 SIGKILL
                if os.name == "nt":
                    self._process.kill()
                else:
                    os.kill(self._process.pid, signal.SIGKILL)
                self._process.wait(timeout=5)

        elif self.app.pid > 0:
            # 尝试通过 PID 停止（跨会话恢复场景）
            try:
                if os.name == "nt":
                    subprocess.run(["taskkill", "/F", "/PID", str(self.app.pid)],
                                   capture_output=True)
                else:
                    os.kill(self.app.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass

        self._stop_event.set()
        # cgroup 兜底终止整棵子进程树（独立用户模式下必需）
        self._kill_cgroup()
        self._cleanup_cgroup()
        self._cleanup_seccomp_file()
        # 停止前补写最后一条日志，并确保其刷入数据库后再关闭文件句柄
        self._write_log("system", "应用已停止")
        self._flush_buffer_to_db()
        with self._log_lock:
            self._close_log_file()
        self.app.pid = -1
        self.app.status = "stopped"
        self.db.commit()

    def _kill_cgroup(self):
        """向 cgroup.kill 写入 1，终止该 cgroup 内所有进程"""
        if not self._cgroup_path:
            return
        try:
            with open(os.path.join(self._cgroup_path, "cgroup.kill"), "w") as f:
                f.write("1")
        except OSError:
            pass

    def _cleanup_cgroup(self):
        """清理应用 cgroup 目录（进程退出/终止后）"""
        if not self._cgroup_path:
            return
        try:
            os.rmdir(self._cgroup_path)
        except OSError:
            pass
        try:
            os.rmdir(os.path.dirname(self._cgroup_path))
        except OSError:
            pass
        self._cgroup_path = ""

    def _cleanup_seccomp_file(self):
        """清理 seccomp 过滤器临时文件（进程已退出后调用，避免删除过早）"""
        if not self._seccomp_file:
            return
        try:
            os.remove(self._seccomp_file)
        except OSError:
            pass
        self._seccomp_file = ""

    def get_status(self) -> dict:
        """获取应用运行状态"""
        is_running = False
        if self._process:
            is_running = self._process.poll() is None
        elif self.app.pid > 0:
            # 检查 PID 是否存在
            if os.name == "nt":
                # Windows: 使用 tasklist /FI "PID eq {pid}" /NH /FO CSV
                result = subprocess.run(
                    ["tasklist", "/FI", f"PID eq {self.app.pid}", "/NH", "/FO", "CSV"],
                    capture_output=True, text=True
                )
                # CSV 格式: "name","pid","session","session#","mem"
                is_running = f'"{self.app.pid}"' in result.stdout
            else:
                try:
                    os.kill(self.app.pid, 0)
                    is_running = True
                except (OSError, PermissionError):
                    is_running = False

        return {
            "app_id": self.app.app_id,
            "status": "running" if is_running else "stopped",
            "pid": self.app.pid if is_running else -1,
        }

    # ----------------------------------------------------------------
    # 日志管理
    # ----------------------------------------------------------------

    def _capture_output(self, pipe, log_type: str):
        """捕获子进程输出流并写入日志"""
        try:
            # 注意：readline() 返回 bytes，EOF 时返回 b""，哨兵必须是 b""，
            # 否则 EOF 后循环永不终止（空转 CPU）。
            for line in iter(pipe.readline, b""):
                if self._stop_event.is_set():
                    break
                if line:
                    text = line.decode("utf-8", errors="replace").rstrip()
                    self._write_log(log_type, text)
        except Exception:
            pass
        finally:
            pipe.close()

    def _watch_process(self):
        """后台等待子进程退出，退出后将状态同步为 error（手动停止除外）"""
        try:
            rc = self._process.wait()
        except Exception:
            return

        # 短暂等待，避免与手动 stop() 竞争导致状态被误写
        time.sleep(0.5)
        if self._stop_event.is_set():
            return  # 手动停止，状态已由 stop() 处理

        # 结束捕获/刷写线程并刷写剩余日志
        self._stop_event.set()
        self._flush_stop.set()
        self._flush_buffer_to_db()
        # 清理 cgroup（进程已退出，目录可移除）
        self._kill_cgroup()
        self._cleanup_cgroup()
        self._cleanup_seccomp_file()

        # 使用独立数据库会话更新状态（当前会话可能属于其他线程）
        try:
            from app.database import SessionLocal
            session = SessionLocal()
            try:
                row = (
                    session.query(MicroApp)
                    .filter(MicroApp.app_id == self.app.app_id)
                    .first()
                )
                if (
                    row is not None
                    and row.pid == self._process.pid
                    and row.status == "running"
                ):
                    row.status = "error"
                    row.pid = -1
                    row.port = 0
                    session.commit()
                    logger.warning(
                        f"微应用 {self.app.app_id} 进程已退出 (rc={rc})，状态已置为 error"
                    )
            finally:
                session.close()
        except Exception as e:
            logger.error(f"更新微应用 {self.app.app_id} 退出状态失败: {e}")

    def _write_log(self, log_type: str, message: str):
        """写入日志到日志文件（复用句柄，按天/大小轮转）和缓冲队列"""
        # 实时写入日志文件
        try:
            from datetime import datetime
            now = datetime.now()
            today = now.strftime("%Y-%m-%d")
            line = f"[{now.isoformat()}][{log_type}] {message}\n"
            with self._log_lock:
                if self._log_fp is None or self._log_fp_date != today:
                    self._close_log_file()
                    self._open_log_file(today)
                if self._log_fp is not None:
                    max_bytes = getattr(settings, "log_max_bytes", 0) or 0
                    if max_bytes > 0 and self._log_bytes + len(line) > max_bytes:
                        self._rotate_log_file(today)
                        self._open_log_file(today)
                    self._log_fp.write(line)
                    self._log_fp.flush()
                    self._log_bytes += len(line)
        except (IOError, OSError, ValueError):
            pass

        # 缓冲到队列，等待批量刷写到数据库
        with self._buffer_lock:
            self._log_buffer.append((log_type, message))

    def _open_log_file(self, today: str):
        """打开当日日志文件（缓存句柄）"""
        try:
            log_path = os.path.join(settings.logs_dir, f"{self.app.app_id}.{today}.log")
            self._log_fp = open(log_path, "a", encoding="utf-8")
            self._log_fp_date = today
            self._log_bytes = os.path.getsize(log_path)
        except OSError:
            self._log_fp = None
            self._log_fp_date = ""
            self._log_bytes = 0

    def _rotate_log_file(self, today: str):
        """按大小轮转：{app_id}.{today}.log → {app_id}.{today}.N.log"""
        if self._log_fp is None:
            return
        self._close_log_file()
        base = os.path.join(settings.logs_dir, f"{self.app.app_id}.{today}")
        index = 1
        while os.path.exists(f"{base}.{index}.log"):
            index += 1
        try:
            os.replace(f"{base}.log", f"{base}.{index}.log")
        except OSError:
            pass

    def _close_log_file(self):
        """关闭并清空缓存的日志句柄（调用方需持有 _log_lock）"""
        if self._log_fp is not None:
            try:
                self._log_fp.close()
            except OSError:
                pass
            self._log_fp = None
        self._log_fp_date = ""
        self._log_bytes = 0

    def _flush_log_buffer(self):
        """后台线程：每秒将缓冲日志批量写入数据库"""
        while not self._flush_stop.is_set():
            self._flush_stop.wait(timeout=1.0)
            self._flush_buffer_to_db()

    def _flush_buffer_to_db(self):
        """
        将缓冲队列中的日志批量写入数据库。

        使用独立的 SessionLocal 会话而非构造时传入的请求级会话：
        该函数由后台刷写线程调用，会存活到 HTTP 请求结束之后，
        而请求级会话在请求返回后即被 get_db 关闭。
        """
        with self._buffer_lock:
            if not self._log_buffer:
                return
            items = list(self._log_buffer)
            self._log_buffer.clear()

        try:
            from app.database import SessionLocal
            session = SessionLocal()
            try:
                for log_type, message in items:
                    log = AppLog(app_id=self.app.app_id, log_type=log_type, message=message)
                    session.add(log)
                session.commit()
            finally:
                session.close()
        except Exception:
            logger.warning(f"应用 {self.app.app_id} 日志入库失败，已丢弃 {len(items)} 条")

    def get_logs(self, limit: int = 100, offset: int = 0) -> list:
        """从数据库查询日志"""
        logs = (
            self.db.query(AppLog)
            .filter(AppLog.app_id == self.app.app_id)
            .order_by(AppLog.created_at.desc())
            .offset(offset)
            .limit(limit)
            .all()
        )
        return [log.to_dict() for log in logs]

    def cleanup(self):
        """清理应用目录（卸载时调用）"""
        self.stop()
        with self._log_lock:
            self._close_log_file()
        if os.path.exists(self.app_dir):
            shutil.rmtree(self.app_dir, ignore_errors=True)
        # 删除该应用所有日期的日志文件
        import glob
        for f in glob.glob(os.path.join(settings.logs_dir, f"{self.app.app_id}.*.log")):
            try:
                os.remove(f)
            except OSError:
                pass


def run_app_in_sandbox(app: MicroApp, db: Session) -> int:
    """
    快捷函数：在沙箱中运行微应用

    1. 分配访问端口
    2. 创建/复用 venv
    3. 安装依赖
    4. 启动子进程
    """
    if not _begin_start(app.app_id):
        raise SandboxError("应用正在启动中，请稍候再试")
    sandbox = None
    try:
        # 分配端口并落库（全局锁：分配+提交原子化，避免两个应用分到同一端口）
        with _port_alloc_lock:
            app.port = allocate_port(db, app.app_id)
            app.updated_at = utcnow()
            db.commit()

        sandbox = MicroAppSandbox(app, db)
        sandbox.create_venv()
        sandbox.install_dependencies()
        sandbox.write_runtime_config()
        pid = sandbox.start()

        return pid
    except Exception:
        # 启动失败时回收端口，避免端口池被泄漏占用
        try:
            db.rollback()
            app.port = 0
            db.commit()
        except Exception:
            pass
        # 回收可能已创建的 cgroup
        if sandbox is not None:
            try:
                sandbox._kill_cgroup()
                sandbox._cleanup_cgroup()
                sandbox._cleanup_seccomp_file()
            except Exception:
                pass
        raise
    finally:
        _end_start(app.app_id)
