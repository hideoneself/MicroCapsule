"""
微舱（MicroCapsule）配置管理模块

从 config.ini 和环境变量中读取配置，支持数据库连接字符串可配置化。
首次启动时自动生成随机 secret_key 并持久化。
"""
import configparser
import os
import secrets
from pathlib import Path
from typing import Optional


class Settings:
    """平台全局配置，单例模式"""

    _instance: Optional["Settings"] = None

    def __new__(cls, *args, **kwargs):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __init__(self, config_path: Optional[str] = None):
        if hasattr(self, "_initialized") and self._initialized:
            return
        self._initialized = True

        self._config = configparser.ConfigParser()
        config_file = config_path or os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config.ini"
        )
        self._config_file = config_file
        self._config.read(config_file, encoding="utf-8")

        # --- 数据库 ---
        self.database_connection: str = self._config.get(
            "database", "connection", fallback="sqlite:///./data/platform.db"
        )

        # --- 平台路径 ---
        base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        self.apps_dir: str = self._path("apps_dir", base_dir, "apps")
        self.uploads_dir: str = self._path("uploads_dir", base_dir, "uploads")
        self.logs_dir: str = self._path("logs_dir", base_dir, "logs")
        self.data_dir: str = self._path("data_dir", base_dir, "data")

        # --- 资源限制 ---
        self.default_max_memory_mb: int = self._config.getint(
            "platform", "default_max_memory_mb", fallback=2048
        )
        self.default_max_cpu_time_s: int = self._config.getint(
            "platform", "default_max_cpu_time_s", fallback=300
        )

        # --- 安全 ---
        self.static_scan_enabled: bool = self._config.getboolean(
            "security", "static_scan_enabled", fallback=True
        )
        # 微应用沙箱运行用户（留空 = 与平台同用户运行；由 install.sh 隔离模式写入）
        self.sandbox_user: str = self._config.get(
            "security", "sandbox_user", fallback=""
        ).strip()
        # 是否启用 seccomp 危险系统调用拦截
        self.seccomp_enabled: bool = self._config.getboolean(
            "security", "seccomp_enabled", fallback=True
        )
        # 容器沙箱运行方式：bwrap=rootless bubblewrap 容器；留空=进程级沙箱
        self.container_runtime: str = self._config.get(
            "security", "container_runtime", fallback=""
        ).strip().lower()
        # 容器沙箱是否共享宿主网络（bwrap 模式；关闭后应用完全断网）
        self.container_share_net: bool = self._config.getboolean(
            "security", "container_share_net", fallback=True
        )
        # 可信反向代理来源（逗号分隔 IP；留空=不信任 X-Forwarded-For，防伪造绕过限流）
        self.trusted_proxies: str = self._config.get(
            "security", "trusted_proxies", fallback=""
        ).strip()

        # --- 服务 ---
        self.host: str = self._config.get("server", "host", fallback="0.0.0.0")
        self.port: int = self._config.getint("server", "port", fallback=8080)

        # --- 日志 ---
        self.log_max_bytes: int = self._config.getint(
            "logging", "max_bytes", fallback=50 * 1024 * 1024
        )
        self.log_backup_days: int = self._config.getint(
            "logging", "backup_days", fallback=30
        )

        # --- Secret Key（首次启动自动生成并持久化） ---
        self.secret_key: str = self._ensure_secret_key()

        # 确保目录存在
        for d in [self.apps_dir, self.uploads_dir, self.logs_dir, self.data_dir]:
            Path(d).mkdir(parents=True, exist_ok=True)

    def _ensure_secret_key(self) -> str:
        """确保 secret_key 存在且安全：首次启动自动生成并写入 config.ini"""
        key = self._config.get("server", "secret_key", fallback=None)
        if key and key not in (
            "microcapsule-dev-key",
            "microcapsule-secret-key-change-in-production",
            "",
        ):
            return key

        # 生成 32 字节随机密钥
        new_key = secrets.token_hex(32)
        self._config.set("server", "secret_key", new_key)
        try:
            with open(self._config_file, "w", encoding="utf-8") as f:
                self._config.write(f)
        except Exception as e:
            # 写入失败时仍使用内存密钥，但必须明确告警：重启后密钥变化会使所有登录态失效
            import logging
            logging.getLogger("microcapsule.config").warning(
                "无法将 secret_key 持久化到 %s（%s）：重启后所有用户登录态将失效，"
                "请确认该文件对运行用户可写",
                self._config_file, e,
            )
        return new_key

    def _path(self, key: str, base: str, default_rel: str) -> str:
        val = self._config.get("platform", key, fallback=None)
        if val is None:
            val = os.path.join(base, default_rel)
        if not os.path.isabs(val):
            val = os.path.join(base, val)
        return os.path.normpath(val)


settings = Settings()
