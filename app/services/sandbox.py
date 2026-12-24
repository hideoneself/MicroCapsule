"""
微应用沙箱执行引擎

提供进程级隔离的微应用运行环境，支持：
- ZIP 解压与结构校验
- Bubblewrap 内创建独立 venv 虚拟环境
- 离线 Wheel 依赖安装（--no-index --find-links）
- 独立子进程调度与 PID 管理
- 实时 stdout/stderr 日志捕获（带批量写入优化）
- 执行前强制进入 cgroup，限制内存、CPU 配额和进程数量
"""
import collections
from concurrent.futures import ThreadPoolExecutor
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

# Linux parent-death signaling follows the thread that creates the child.
# Recovery/request threads may finish while an app must continue running.
# Keep the creator alive for the platform lifetime; retain --die-with-parent.
_process_launcher = ThreadPoolExecutor(max_workers=1, thread_name_prefix='microapp-launcher')


def spawn_app_process(*args, **kwargs):
    return _process_launcher.submit(subprocess.Popen, *args, **kwargs).result()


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
            path = os.path.join("/sys/fs/cgroup", rel.lstrip("/"))
            # systemd places the platform in an empty leaf so the delegated
            # service root can enable controllers for sibling app groups.
            return os.path.dirname(path) if os.path.basename(path) == "platform" else path
    except OSError:
        pass
    return ""


_cgroup_setup_lock = threading.Lock()
_live_sandboxes = {}
_live_lock = threading.Lock()


def setup_cgroup(app_id: str, memory_mb: int) -> str:
    """Prepare a delegated cgroup with mandatory memory, CPU and PID limits."""
    if not APP_ID_RE.fullmatch(app_id):
        return ""
    base = cgroup_base()
    if not base:
        return ""
    parent = Path(base) / "apps"
    cg = parent / app_id
    try:
        with _cgroup_setup_lock:
            for node in (Path(base), parent):
                node.mkdir(exist_ok=True)
                available = (node / "cgroup.controllers").read_text().split()
                if not {"cpu", "memory", "pids"}.issubset(available):
                    raise OSError("cpu/memory/pids controllers are not delegated")
                (node / "cgroup.subtree_control").write_text("+cpu +memory +pids")
            service_limit = (Path(base) / 'memory.max').read_text().strip()
            if service_limit == 'max':
                meminfo = dict(line.split(':', 1) for line in Path('/proc/meminfo').read_text().splitlines())
                service_limit = int(meminfo['MemTotal'].split()[0]) * 1024 * 3 // 4
            apps_budget = int(service_limit) - getattr(settings, 'platform_reserve_mb', 256) * 1048576
            if apps_budget < 64 * 1048576:
                raise OSError('Insufficient service memory budget for isolated apps')
            (parent / 'memory.max').write_text(str(apps_budget))
            (parent / 'memory.swap.max').write_text('0')
            cg.mkdir(exist_ok=True)
            # Do not reuse an occupied group, including leftovers from a failed run.
            if (cg / "cgroup.procs").read_text().strip():
                raise OSError("Application cgroup is still occupied")
            limits = {
                "memory.max": str(max(int(memory_mb), 64) * 1024 * 1024),
                "memory.swap.max": "0",
                "memory.oom.group": "1",
                "pids.max": str(getattr(settings, "sandbox_pids_limit", 128)),
                "cpu.max": f"{int(getattr(settings, 'sandbox_cpu_quota', 1.0) * 100000)} 100000",
            }
            for name, value in limits.items():
                (cg / name).write_text(value)
        return str(cg)
    except (OSError, ValueError) as error:
        logger.error("Cannot configure application cgroup")
        return ""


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
    """Compatibility entry point; CPU limits are applied by the trusted launcher."""
    from app.services.bubblewrap import build_command
    return build_command([python_path, main_py], app_dir, share_net=share_net)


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
        from app.services.task_history import scheduled_run_id
        self.scheduled_run_id = scheduled_run_id.get()
        self.app_id = app.app_id  # Immutable identity for background threads after Session.close().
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

    def _require_bwrap(self):
        if settings.container_runtime != "bwrap":
            raise SandboxError("Python 微应用要求 container_runtime=bwrap，请完成 Bubblewrap 配置")
        if not shutil.which("/usr/bin/bwrap"):
            raise SandboxError("未安装 /usr/bin/bwrap，已拒绝启动；不会降级到普通进程")

    def _bwrap_command(self, command, *, share_net, preparing=False):
        from app.services.bubblewrap import build_command, launcher_command
        self._require_bwrap()
        if not self._cgroup_path:
            self._cgroup_path = setup_cgroup(
                self.app_id,
                self.app.max_memory_mb or settings.default_max_memory_mb,
            )
        if not self._cgroup_path:
            raise SandboxError("cgroup 资源限制不可用，已拒绝启动；请检查 systemd DelegateSubgroup=platform")
        try:
            wrapped = build_command(command, self.app_dir, share_net=share_net,
                                    port=self.app.port or 5000)
            if not preparing:
                from app.services.nas import inject
                inject(wrapped, self.app_id)
        except ValueError as error:
            raise SandboxError(str(error)) from error
        from app.services.operations import cpu_budget
        return launcher_command(wrapped, self._cgroup_path, 300 if preparing else cpu_budget(self.app))

    def _docker_runtime(self):
        from app.services.docker_python_runtime import DockerPythonRuntime, uses_docker_python
        return DockerPythonRuntime(self.db) if uses_docker_python(self.app) else None

    def create_venv(self) -> str:
        """Create the application environment inside its filesystem sandbox."""
        docker = self._docker_runtime()
        if docker is not None:
            docker.prepare(self.app)
            return self.venv_dir
        from app.services.bubblewrap import clean_environment
        self._require_bwrap()
        # Do not follow an app-supplied symlink while creating the environment.
        if os.path.islink(self.app_dir) or os.path.islink(self.venv_dir):
            raise SandboxError("应用目录或 venv 不能是符号链接")
        if os.path.exists(self.venv_dir):
            shutil.rmtree(self.venv_dir)
        base_python = getattr(sys, "_base_executable", sys.executable)
        command = self._bwrap_command(
            [base_python, "-I", "-S", "-m", "venv", "--copies", self.venv_dir],
            share_net=False, preparing=True,
        )
        try:
            result = subprocess.run(command, capture_output=True, text=True,
                                    timeout=90, env=clean_environment())
        except (OSError, subprocess.TimeoutExpired) as error:
            raise SandboxError(f"隔离环境创建失败: {error}") from error
        if result.returncode:
            raise SandboxError("隔离环境创建失败（请检查 Bubblewrap/AppArmor/cgroup）: " + result.stderr[-1500:])
        return self.venv_dir

    def install_dependencies(self) -> None:
        """Install binary wheels offline, inside Bubblewrap with networking disabled."""
        from app.services.bubblewrap import clean_environment
        if self._docker_runtime() is not None:
            # Agent prepare performs both virtualenv creation and offline pip.
            return
        req_file = os.path.join(self.app_dir, "requirements.txt")
        if not os.path.exists(req_file):
            return
        if not self.venv_dir or not os.path.isfile(os.path.join(self.venv_dir, "bin", "python")):
            raise SandboxError("应用虚拟环境不可用，禁止使用平台 Python 安装依赖")
        python_path = os.path.join(self.venv_dir, "bin", "python")
        command = self._bwrap_command([
            python_path, "-I", "-m", "pip", "--isolated", "install", "--no-index",
            "--only-binary=:all:", "--no-cache-dir", "--disable-pip-version-check",
            "--find-links", os.path.join(self.app_dir, "packages"), "-r", req_file,
        ], share_net=False, preparing=True)
        try:
            result = subprocess.run(command, capture_output=True, text=True,
                                    timeout=300, env=clean_environment())
        except (OSError, subprocess.TimeoutExpired) as error:
            raise SandboxError(f"隔离依赖安装失败: {error}") from error
        if result.returncode:
            raise SandboxError("离线依赖安装失败，请补齐 packages/*.whl: " + result.stderr[-1500:])
        self._write_log("system", "依赖已在 Bubblewrap 内离线安装完成")

    # ----------------------------------------------------------------
    # 子进程执行与生命周期
    # ----------------------------------------------------------------

    def write_runtime_config(self):
        """Atomically replace config files without following app-created symlinks."""
        if os.path.islink(self.app_dir):
            raise SandboxError("应用目录不能是符号链接")
        try:
            config = json.dumps(json.loads(self.app.runtime_config or "{}"), ensure_ascii=False, indent=2)
            contents = {"runtime_config.json": config, ".env": self.app.runtime_env or ""}
            for name, content in contents.items():
                fd, temporary = tempfile.mkstemp(prefix=".mc-config-", dir=self.app_dir)
                try:
                    with os.fdopen(fd, "w", encoding="utf-8") as stream:
                        stream.write(content + "\n")
                    os.replace(temporary, os.path.join(self.app_dir, name))
                finally:
                    if os.path.exists(temporary):
                        os.unlink(temporary)
        except (OSError, ValueError) as error:
            raise SandboxError(f"无法写入应用配置: {error}") from error

    def start(self) -> int:
        """
        启动微应用（独立子进程）

        返回 PID，并在独立线程中捕获 stdout/stderr。
        """
        docker = self._docker_runtime()
        if docker is not None:
            return docker.start(self.app).pid
        from app.services.operations import STOPPING
        if STOPPING.is_set():
            raise SandboxError('平台正在停止，已取消应用启动')
        main_py = os.path.join(self.app_dir, "main.py")
        if not os.path.exists(main_py):
            raise SandboxError(f"main.py 不存在于 {self.app_dir}")

        from app.services.bubblewrap import clean_environment
        if not self.venv_dir:
            raise SandboxError("应用虚拟环境不可用")
        python_path = os.path.join(self.venv_dir, "bin", "python")
        if not os.path.isfile(python_path):
            raise SandboxError("应用虚拟环境 Python 不存在；不会降级使用平台 Python")
        network = getattr(self.app, 'network_mode', 'shared')
        cmd = self._bwrap_command([python_path, main_py], share_net=settings.container_share_net and network != 'none')
        self._run_cmd = cmd
        try:
            self._process = spawn_app_process(
                cmd, cwd="/", stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                stdin=subprocess.DEVNULL, env=clean_environment(),
            )
        except OSError as error:
            raise SandboxError(f"Bubblewrap 启动失败: {error}") from error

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


        # 启动日志批量刷写线程
        self._flush_stop.clear()
        self._flush_thread = threading.Thread(
            target=self._flush_log_buffer,
            daemon=True,
        )
        self._flush_thread.start()

        if getattr(self.app, 'execution_mode', 'service') == 'service':
            from app.services.operations import wait_ready
            try:
                wait_ready(self._process, self.app.port, getattr(settings, 'app_startup_timeout_s', 30),
                           getattr(self.app, 'health_path', ''))
            except RuntimeError as error:
                raise SandboxError(str(error)) from error
        # Publish running only after readiness; watcher starts after this commit.
        self.app.last_error = ''
        self.app.pid = self._process.pid
        self.app.status = "running"
        self.db.commit()
        with _live_lock:
            _live_sandboxes[self.app_id] = self
        threading.Thread(target=self._watch_process, daemon=True).start()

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

    def stop(self, *, preserve_restart_budget=False) -> None:
        """停止微应用进程，与同应用的新启动和退出清理串行。"""
        docker = self._docker_runtime()
        if docker is not None:
            return docker.stop(self.app)
        from app.services.operations import app_operation_lock
        with app_operation_lock(self.app_id):
            self._stop_locked(preserve_restart_budget=preserve_restart_budget)

    def _stop_locked(self, *, preserve_restart_budget=False) -> None:
        if not self._cgroup_path:
            base = cgroup_base()
            if base:
                candidate = os.path.join(base, "apps", self.app_id)
                if os.path.isdir(candidate):
                    self._cgroup_path = candidate
        with _live_lock:
            active = _live_sandboxes.pop(self.app_id, None)
            if active is not None:
                active._stop_event.set()
                active._flush_stop.set()
                active._close_log_file()
        self._stop_event.set()
        # Cancel any pending maintenance recovery after a manual stop.
        if not preserve_restart_budget and hasattr(self.app, 'restart_limit'):
            self.app.restart_count = self.app.restart_limit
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

        elif self.app.pid > 0 and settings.container_runtime != "bwrap":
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
        if active is not None:
            from app.services.task_history import finish_run
            finish_run(self.db, active.scheduled_run_id, "interrupted", "manual_or_platform_stop")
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
        # Keep the shared apps/ parent; another application may be starting.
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
        docker = self._docker_runtime()
        if docker is not None:
            return docker.status(self.app)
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
            "app_id": self.app_id,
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
        from app.services.operations import app_operation_lock
        with app_operation_lock(self.app_id):
            if self._stop_event.is_set():
                return  # 手动停止，状态已由 stop() 处理

            with _live_lock:
                if _live_sandboxes.get(self.app_id) is not self:
                    return
                _live_sandboxes.pop(self.app_id, None)
            # 结束捕获/刷写线程并刷写剩余日志
            self._stop_event.set()
            self._flush_stop.set()
            self._flush_buffer_to_db()
            # 清理 cgroup（进程已退出，目录可移除）
            self._kill_cgroup()
            self._cleanup_cgroup()
            self._cleanup_seccomp_file()
            with self._log_lock:
                self._close_log_file()

            # 使用独立数据库会话更新状态（当前会话可能属于其他线程）
            try:
                from app.database import SessionLocal
                session = SessionLocal()
                try:
                    row = (
                        session.query(MicroApp)
                        .filter(MicroApp.app_id == self.app_id)
                        .first()
                    )
                    if (
                        row is not None
                        and row.pid == self._process.pid
                        and row.status == "running"
                    ):
                        completed = rc == 0 and getattr(row, 'execution_mode', 'service') == 'task'
                        row.status = "stopped" if completed else "error"
                        row.last_error = '' if completed else f'应用退出，退出码 {rc}（-9 可能为内存超限）'
                        row.pid = -1
                        row.port = 0
                        from app.services.task_history import finish_run
                        finish_run(session, self.scheduled_run_id, "completed" if completed else "failed",
                                   "" if completed else f"exit_code:{rc}")
                        session.commit()
                        logger.log(
                            logging.INFO if completed else logging.WARNING,
                            f"微应用 {self.app_id} 进程已退出 (rc={rc})，状态已置为 {row.status}"
                        )
                finally:
                    session.close()
            except Exception as e:
                logger.error("更新应用退出状态失败 code=runtime_persistence_failed")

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
            log_path = os.path.join(settings.logs_dir, f"{self.app_id}.{today}.log")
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
        base = os.path.join(settings.logs_dir, f"{self.app_id}.{today}")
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
                    log = AppLog(app_id=self.app_id, log_type=log_type, message=message)
                    session.add(log)
                session.commit()
            finally:
                session.close()
        except Exception:
            logger.warning(f"应用 {self.app_id} 日志入库失败，已丢弃 {len(items)} 条")

    def get_logs(self, limit: int = 100, offset: int = 0, include_history: bool = False) -> list:
        """从数据库查询日志"""
        docker = self._docker_runtime()
        if docker is not None:
            return docker.logs(self.app, limit, offset, include_history)
        query = self.db.query(AppLog).filter(AppLog.app_id == self.app_id)
        if not include_history:
            from app.log_utils import local_day_utc_bounds
            start, end = local_day_utc_bounds()
            query = query.filter(AppLog.created_at >= start, AppLog.created_at < end)
        logs = (
            query.order_by(AppLog.created_at.desc())
            .offset(offset)
            .limit(limit)
            .all()
        )
        return [log.to_dict() for log in logs]

    def cleanup(self):
        """清理应用目录（卸载时调用）"""
        docker = self._docker_runtime()
        if docker is not None:
            docker.remove(self.app)
        else:
            self.stop()
        with self._log_lock:
            self._close_log_file()
        if os.path.exists(self.app_dir):
            shutil.rmtree(self.app_dir, ignore_errors=True)
        # 删除该应用所有日期的日志文件
        import glob
        for f in glob.glob(os.path.join(settings.logs_dir, f"{self.app_id}.*.log")):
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
    from app.services.docker_python_runtime import DockerPythonRuntime, uses_docker_python
    if uses_docker_python(app):
        return DockerPythonRuntime(db).start(app).pid
    if not _begin_start(app.app_id):
        raise SandboxError("应用正在启动中，请稍候再试")
    sandbox = None
    from app.services.operations import START_GATE, STOPPING, check_memory, check_disk, directory_bytes
    acquired = START_GATE.acquire(timeout=600)
    try:
        if not acquired:
            raise SandboxError('启动排队超时，请稍后重试')
        if STOPPING.is_set():
            raise SandboxError('平台正在停止，已取消应用启动')
        check_memory(app.max_memory_mb or settings.default_max_memory_mb,
                     getattr(settings, 'platform_reserve_mb', 256))
        check_disk(settings.apps_dir)
        app_path = os.path.join(settings.apps_dir, app.app_id)
        if directory_bytes(app_path) > getattr(app, 'max_disk_mb', 1024)*1048576:
            raise SandboxError('应用目录超过磁盘容量上限')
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
    except Exception as error:
        # 启动失败时回收端口，避免端口池被泄漏占用
        try:
            db.rollback()
            app.port = 0
            app.pid = -1
            app.status = "error"
            app.last_error = str(error)[:2000]
            db.commit()
        except Exception:
            pass
        # 回收可能已创建的 cgroup
        if sandbox is not None:
            try:
                sandbox._stop_event.set()
                sandbox._flush_stop.set()
                sandbox._kill_cgroup()
                sandbox._cleanup_cgroup()
                sandbox._close_log_file()
                sandbox._cleanup_seccomp_file()
            except Exception:
                pass
        if isinstance(error, RuntimeError) and not isinstance(error, SandboxError):
            raise SandboxError(str(error)) from error
        raise
    finally:
        if acquired:
            START_GATE.release()
        _end_start(app.app_id)
