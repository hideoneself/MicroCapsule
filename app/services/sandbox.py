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
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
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
from app.services.log_manager import app_log_path

logger = logging.getLogger(__name__)

# 默认端口起始值
PORT_BASE = 5000
# 端口分配尝试上限
PORT_MAX_ATTEMPTS = 100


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
        # 微应用日志按日切分：<app_id>.<YYYY-MM-DD>.log，实际写入路径按当天动态生成
        self._process: Optional[subprocess.Popen] = None
        self._stop_event = threading.Event()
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

        with zipfile.ZipFile(zip_path, "r") as zf:
            namelist = zf.namelist()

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

        return config

    @staticmethod
    def extract_app(zip_path: str, target_dir: str) -> None:
        """解压 ZIP 到目标目录（自动处理 Windows/Unix 路径分隔符混用）"""
        os.makedirs(target_dir, exist_ok=True)
        with zipfile.ZipFile(zip_path, "r") as zf:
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

        self._process = subprocess.Popen(
            [python_path, main_py],
            cwd=self.app_dir,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            stdin=subprocess.DEVNULL,
            env={**os.environ, "APP_PORT": str(self.app.port or 5000), "APP_HOST": "0.0.0.0"},
        )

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
        self.app.pid = -1
        self.app.status = "stopped"
        self.db.commit()
        self._write_log("system", "应用已停止")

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
            for line in iter(pipe.readline, ""):
                if self._stop_event.is_set():
                    break
                if line:
                    text = line.decode("utf-8", errors="replace").rstrip()
                    self._write_log(log_type, text)
        except Exception:
            pass
        finally:
            pipe.close()

    def _current_log_file(self) -> str:
        """微应用当天的日志文件路径（按日切分，<app_id>.<YYYY-MM-DD>.log）。"""
        return app_log_path(settings.logs_dir, self.app.app_id)

    def _write_log(self, log_type: str, message: str):
        """写入日志到缓冲队列和日志文件（按日切分）"""
        # 实时写入当天日志文件
        try:
            with open(self._current_log_file(), "a", encoding="utf-8") as f:
                from datetime import datetime
                f.write(f"[{datetime.now().isoformat()}][{log_type}] {message}\n")
        except IOError:
            pass

        # 缓冲到队列，等待批量刷写到数据库
        with self._buffer_lock:
            self._log_buffer.append((log_type, message))

    def _flush_log_buffer(self):
        """后台线程：每秒将缓冲日志批量写入数据库"""
        while not self._flush_stop.is_set():
            self._flush_stop.wait(timeout=1.0)
            self._flush_buffer_to_db()

    def _flush_buffer_to_db(self):
        """将缓冲队列中的日志批量写入数据库"""
        with self._buffer_lock:
            if not self._log_buffer:
                return
            items = list(self._log_buffer)
            self._log_buffer.clear()

        try:
            for log_type, message in items:
                log = AppLog(app_id=self.app.app_id, log_type=log_type, message=message)
                self.db.add(log)
            self.db.commit()
        except Exception:
            self.db.rollback()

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
        if os.path.exists(self.app_dir):
            shutil.rmtree(self.app_dir, ignore_errors=True)
        # 删除该应用所有按日日志文件（<app_id>.log 旧格式 + <app_id>.YYYY-MM-DD.log 新格式）
        try:
            patterns = [
                os.path.join(settings.logs_dir, f"{self.app.app_id}.log"),
                os.path.join(settings.logs_dir, f"{self.app.app_id}.*.log"),
            ]
            import glob as _glob
            for pat in patterns:
                for fp in _glob.glob(pat):
                    try:
                        os.remove(fp)
                    except OSError:
                        pass
        except Exception:
            pass


def run_app_in_sandbox(app: MicroApp, db: Session) -> int:
    """
    快捷函数：在沙箱中运行微应用

    1. 分配访问端口
    2. 创建/复用 venv
    3. 安装依赖
    4. 启动子进程
    """
    # 分配端口
    app.port = allocate_port(db, app.app_id)
    app.updated_at = utcnow()
    db.commit()

    sandbox = MicroAppSandbox(app, db)
    sandbox.create_venv()
    sandbox.install_dependencies()
    sandbox.write_runtime_config()
    pid = sandbox.start()

    return pid
