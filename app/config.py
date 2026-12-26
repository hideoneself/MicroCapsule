"""
微舱（MicroCapsule）配置管理模块

从 config.ini 和环境变量中读取配置，支持数据库连接字符串可配置化。
首次启动时自动生成随机 secret_key 并持久化。
"""
import configparser
from contextlib import closing
from dataclasses import asdict
import ipaddress
import json
import os
import re
import secrets
import sqlite3
import stat
import tempfile
import threading
from pathlib import Path
from typing import Optional

from app.services.login_access import LoginAccessRules


SECURITY_POLICY_FIELDS = {
    "account_failure_limit": ("login_account_failure_limit", "login_account_failure_limit", 5, 3, 20),
    "account_lock_seconds": ("login_account_lock_seconds", "login_account_lock_seconds", 900, 60, 86400),
    "ip_attempt_limit": ("login_ip_attempt_limit", "login_ip_attempt_limit", 10, 3, 100),
    "ip_window_seconds": ("login_ip_window_seconds", "login_ip_window_seconds", 60, 10, 3600),
    "session_lifetime_seconds": ("session_lifetime_seconds", "session_lifetime_seconds", 43200, 3600, 604800),
    "session_idle_seconds": ("session_idle_seconds", "session_idle_seconds", 1800, 300, 86400),
    "session_touch_seconds": ("session_touch_seconds", "session_touch_seconds", 60, 10, 3600),
    "retention_seconds": ("login_security_retention_seconds", "login_security_retention_seconds", 2592000, 3600, 31536000),
    "prune_batch_size": ("login_security_prune_batch_size", "login_security_prune_batch_size", 500, 1, 5000),
}
_security_policy_write_lock = threading.Lock()


def validate_security_policy_values(values):
    """Return a strict, bounded public policy mapping."""
    if not isinstance(values, dict) or set(values) != set(SECURITY_POLICY_FIELDS):
        raise ValueError("security policy fields are incomplete or unknown")
    result = {}
    for public_name, (_config_key, _attribute, _default, lower, upper) in SECURITY_POLICY_FIELDS.items():
        value = values[public_name]
        if isinstance(value, bool) or not isinstance(value, int) or not lower <= value <= upper:
            raise ValueError(f"{public_name} must be between {lower} and {upper}")
        result[public_name] = value
    if result["session_idle_seconds"] >= result["session_lifetime_seconds"]:
        raise ValueError("session_idle_seconds must be less than session_lifetime_seconds")
    if result["session_touch_seconds"] >= result["session_idle_seconds"]:
        raise ValueError("session_touch_seconds must be less than session_idle_seconds")
    return result


def security_policy_values(target_settings):
    return {
        public_name: int(getattr(target_settings, attribute, default))
        for public_name, (_config_key, attribute, default, _lower, _upper)
        in SECURITY_POLICY_FIELDS.items()
    }


def _copy_config(parser):
    copied = configparser.ConfigParser(interpolation=None)
    for section in parser.sections():
        copied[section] = dict(parser.items(section, raw=True))
    return copied


def _persist_security_section(section, values, target_settings, runtime_values):
    if os.environ.get("MICROCAPSULE_SCHEMA_PREPARED") == "1":
        raise RuntimeError("prepared deployment configuration is read-only")
    with _security_policy_write_lock:
        updated = _copy_config(target_settings._config)
        if not updated.has_section(section):
            updated.add_section(section)
        for key, value in values.items():
            updated.set(section, key, value)
        _replace_config_file(Path(target_settings._config_file), updated)
        target_settings._config = updated
        for attribute, value in runtime_values.items():
            setattr(target_settings, attribute, value)


def _replace_config_file(config_path, updated):
    temp_name = None
    try:
        mode = stat.S_IMODE(config_path.stat().st_mode) if config_path.exists() else 0o600
        descriptor, temp_name = tempfile.mkstemp(
            prefix=f".{config_path.name}.", suffix=".tmp", dir=str(config_path.parent)
        )
        os.fchmod(descriptor, mode)
        with os.fdopen(descriptor, "w", encoding="utf-8") as output:
            updated.write(output)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temp_name, config_path)
        temp_name = None
        try:
            directory_fd = os.open(config_path.parent, os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        except OSError:
            # The rename is already atomic and durable file data was flushed.
            pass
    finally:
        if temp_name is not None:
            try:
                os.unlink(temp_name)
            except FileNotFoundError:
                pass

def persist_security_policy(values, target_settings):
    """Atomically persist and immediately activate a complete security policy."""
    policy = validate_security_policy_values(values)
    keys = {SECURITY_POLICY_FIELDS[name][0]: str(value) for name, value in policy.items()}
    attrs = {SECURITY_POLICY_FIELDS[name][1]: value for name, value in policy.items()}
    _persist_security_section("security", keys, target_settings, attrs)
    return dict(policy)


def persist_login_access_rules(rules: LoginAccessRules, target_settings):
    values = {key: json.dumps(value) for key, value in asdict(rules).items()}
    _persist_security_section("login_access", values, target_settings, {"login_access_rules": rules})


def persist_registration_setting(enabled: bool, target_settings):
    _persist_security_section(
        "security", {"registration_enabled": str(enabled).lower()},
        target_settings, {"registration_enabled": enabled},
    )


def persist_backup_settings(enabled, hour, retention_days, target_settings):
    _persist_security_section(
        "backup", {"enabled": str(enabled).lower(), "hour": str(hour), "retention_days": str(retention_days)},
        target_settings, {"scheduled_backup_enabled": enabled, "scheduled_backup_hour": hour,
                          "backup_retention_days": retention_days},
    )


# Kept in sync with the standalone host recovery tool and shipped ORM models by tests.
SCHEMA = {
    'users': 'id username password_hash role display_name password_changed password_version last_login_at created_at updated_at',
    'micro_apps': (
        'id app_id name version description owner_id status resume_on_start storage_path '
        'max_memory_mb max_cpu_time_s execution_mode health_path restart_limit restart_count last_error '
        'network_mode max_disk_mb web_ui report_enabled runtime_type image_ref image_digest container_id runtime_host '
        'container_port max_cpu port pid runtime_config runtime_env created_at updated_at'
    ),
    'scheduled_tasks': (
        'id app_id owner_id enabled cron_minute cron_hour cron_day_of_week description last_run_at '
        'last_scheduled_at created_at updated_at'
    ),
    'report_grants': 'id app_id user_id can_generate can_download',
    'report_files': 'id app_id user_id title filename status created_at completed_at',
    'scheduled_runs': 'id task_id started_at finished_at status detail',
    'performance_samples': 'sampled_at cpu_percent memory_percent',
    'health_acknowledgements': 'alert_id user_id acknowledged_at',
    'app_logs': 'id app_id log_type message created_at',
    'platform_logs': 'id kind level logger_name message created_at source_file source_line',
    'app_upload_records': 'id app_id version file_name file_size uploaded_by status scan_findings created_at',
    'platform_upgrades': (
        'id version file_name file_size description uploaded_by status task_id phase safe_message '
        'started_at finished_at created_at'
    ),
    'app_access_grants': 'app_id user_id can_manage',
    'managed_api_audit': 'id user_id target_user_id app_id operation action result created_at',
    'managed_api_grants': 'micro_app_id user_id operation scope_json expires_at',
    'app_launch_tickets': 'digest app_id user_id password_version expires_at',
    'auth_sessions': (
        'session_id user_id created_at expires_at last_seen_at revoked_at revoked_reason '
        'revoked_by_user_id client_ip user_agent device_label password_version'
    ),
    'account_login_security': (
        'username_key consecutive_failures first_failed_at locked_until updated_at'
    ),
    'ip_login_windows': 'client_ip window_started_at attempt_count last_attempt_at',
}
SQLITE_USER_VERSION = 0
ALEMBIC_HEADS = ('019',)
ALEMBIC_OPTIONAL = True


def parse_trusted_proxy_networks(value: str):
    """Parse explicit IP/CIDR trust roots; wildcard trust is intentionally forbidden."""
    if not isinstance(value, str):
        raise ValueError("trusted_proxies must be a comma-separated IP/CIDR list")
    raw = value.strip()
    if not raw:
        return ()
    if len(raw) > 4096:
        raise ValueError("trusted_proxies is too long")
    entries = [entry.strip() for entry in raw.split(",")]
    if len(entries) > 64 or any(not entry for entry in entries):
        raise ValueError("trusted_proxies contains empty or too many entries")
    if "*" in entries:
        raise ValueError("trusted_proxies wildcard is unsafe; configure explicit IP/CIDR values")
    try:
        return tuple(ipaddress.ip_network(entry, strict=False) for entry in entries)
    except ValueError as exc:
        raise ValueError("trusted_proxies contains an invalid IP/CIDR value") from exc


def validate_prepared_database():
    path = Path('/opt/microcapsule-docker/data/platform.db')
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as source:
            info = os.fstat(source.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size < 512 or source.read(16) != b'SQLite format 3\0':
                raise RuntimeError('Prepared Docker database is invalid')
        # The quiesced database must be usable on its own. SQLite may otherwise create
        # WAL/shared-memory files even when opening a file with mode=ro.
        with closing(sqlite3.connect(path.as_uri() + '?mode=ro&immutable=1', uri=True)) as db:
            db.execute('PRAGMA trusted_schema=OFF')
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
            for table, columns in SCHEMA.items():
                present = {row[1] for row in db.execute('PRAGMA table_info(' + table + ')')}
                if table not in tables or not set(columns.split()) <= present:
                    raise RuntimeError('Prepared Docker schema is incomplete')
            if db.execute('PRAGMA user_version').fetchone()[0] != SQLITE_USER_VERSION:
                raise RuntimeError('Unsupported prepared SQLite schema version')
            heads = {row[0] for row in db.execute('SELECT version_num FROM alembic_version')} if 'alembic_version' in tables else set()
            if heads != set(ALEMBIC_HEADS) and (heads or not ALEMBIC_OPTIONAL):
                raise RuntimeError('Unsupported prepared Alembic schema version')
    except (OSError, sqlite3.Error) as exc:
        raise RuntimeError('Prepared Docker database is unavailable or invalid') from exc


def validate_deployment_contract(*, docker_enabled=None, database_connection=None):
    candidate = os.environ.get('MICROCAPSULE_DEPLOYMENT_CANDIDATE')
    prepared = os.environ.get('MICROCAPSULE_SCHEMA_PREPARED')
    if candidate is not None and (candidate != '1' or prepared != '1'):
        raise RuntimeError('Invalid deployment candidate contract')
    if prepared and prepared != '1':
        raise RuntimeError('Invalid prepared Docker schema contract')
    if prepared and docker_enabled is not None and (
        not docker_enabled or database_connection != 'sqlite:////opt/microcapsule-docker/data/platform.db'
    ):
        raise RuntimeError('Invalid prepared Docker schema contract')
    return prepared == '1'


# Reject malformed deployment markers before the Settings singleton can write anything.
validate_deployment_contract()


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

        self._config = configparser.ConfigParser(interpolation=None)
        config_file = config_path or os.environ.get("MICROCAPSULE_CONFIG_FILE") or os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config.ini"
        )
        self._config_file = config_file
        self._config.read(config_file, encoding="utf-8")

        # --- 数据库 ---
        self.database_connection: str = self._config.get(
            "database", "connection", fallback="sqlite:///./data/platform.db"
        )
        prepared = validate_deployment_contract(
            docker_enabled=self._config.getboolean('docker', 'enabled', fallback=False),
            database_connection=self.database_connection,
        )

        if prepared:
            validate_prepared_database()

        # --- 平台路径 ---
        base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        self.project_root: Path = Path(base_dir)
        self.apps_dir: str = self._path("apps_dir", base_dir, "apps")
        self.uploads_dir: str = self._path("uploads_dir", base_dir, "uploads")
        self.logs_dir: str = self._path("logs_dir", base_dir, "logs")
        self.data_dir: str = self._path("data_dir", base_dir, "data")

        # --- 资源限制 ---
        self.default_max_memory_mb: int = self._config.getint(
            "platform", "default_max_memory_mb", fallback=256
        )
        self.default_max_cpu_time_s: int = self._config.getint(
            "platform", "default_max_cpu_time_s", fallback=300
        )

        self.platform_reserve_mb = self._config.getint('platform', 'reserve_memory_mb', fallback=256)
        self.app_startup_timeout_s = self._config.getint('platform', 'app_startup_timeout_s', fallback=30)
        self.frontend_sandbox = self._config.getboolean('security', 'frontend_sandbox', fallback=False)
        if not 64 <= self.platform_reserve_mb <= 65536 or not 1 <= self.app_startup_timeout_s <= 300:
            raise ValueError('Invalid platform reserve or startup timeout')

        # --- OCI 容器运行时 ---
        self.containers_enabled = self._config.getboolean("containers", "enabled", fallback=True)
        self.container_binary = self._config.get("containers", "binary", fallback="/usr/bin/podman").strip()
        self.container_upload_max_bytes = self._config.getint("containers", "upload_max_bytes", fallback=2147483648)
        self.container_pids_limit = self._config.getint("containers", "pids_limit", fallback=256)
        self.container_startup_timeout_s = self._config.getint("containers", "startup_timeout_s", fallback=30)

        # --- Docker runtime agent（默认关闭，兼容既有安装） ---
        self.docker_enabled = self._config.getboolean("docker", "enabled", fallback=False)
        self.docker_agent_socket = self._config.get("docker", "agent_socket", fallback="/run/microcapsule-agent/agent.sock").strip()
        self.docker_agent_secret = self._config.get("docker", "agent_secret", fallback="/run/secrets/microcapsule-agent-secret").strip()
        self.docker_instance_id = self._config.get("docker", "instance_id", fallback="default").strip()
        self.docker_network_name = self._config.get("docker", "network_name", fallback="microcapsule-internal").strip()
        self.docker_python_runner_image = self._config.get("docker", "python_runner_image", fallback="microcapsule/python-runner:1.0.0").strip()
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,31}", self.docker_instance_id):
            raise ValueError("Invalid docker instance_id")
        if any(not os.path.isabs(path) or "\0" in path for path in (self.docker_agent_socket, self.docker_agent_secret)):
            raise ValueError("Docker agent socket and secret paths must be absolute")
        if (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", self.docker_network_name)
                or self.docker_network_name in {"host", "none", "bridge"}):
            raise ValueError("Invalid docker network_name")
        image = self.docker_python_runner_image
        repository = r"(?:[a-z0-9]+(?:[._-][a-z0-9]+)*(?::[0-9]{1,5})?/)*[a-z0-9]+(?:[._-][a-z0-9]+)*"
        tagged = re.fullmatch(repository + r":([A-Za-z0-9_][A-Za-z0-9_.-]{0,127})", image)
        digested = re.fullmatch(repository + r"@sha256:[0-9a-f]{64}", image)
        if not digested and (not tagged or tagged.group(1).lower() == "latest"):
            raise ValueError("Docker python_runner_image must have a version tag or SHA256 digest")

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
            "security", "container_runtime", fallback="bwrap"
        ).strip().lower()
        # 容器沙箱是否共享宿主网络（bwrap 模式；关闭后应用完全断网）
        self.container_share_net: bool = self._config.getboolean(
            "security", "container_share_net", fallback=True
        )
        self.sandbox_pids_limit = self._config.getint("security", "sandbox_pids_limit", fallback=128)
        self.sandbox_cpu_quota = self._config.getfloat("security", "sandbox_cpu_quota", fallback=1.0)
        if not 16 <= self.sandbox_pids_limit <= 4096:
            raise ValueError("sandbox_pids_limit must be between 16 and 4096")
        if not 0.1 <= self.sandbox_cpu_quota <= 64:
            raise ValueError("sandbox_cpu_quota must be between 0.1 and 64")
        # 可信反向代理来源（逗号分隔 IP；留空=不信任 X-Forwarded-For，防伪造绕过限流）
        self.trusted_proxies: str = self._config.get(
            "security", "trusted_proxies", fallback=""
        ).strip()
        self.trusted_proxy_networks = parse_trusted_proxy_networks(self.trusted_proxies)

        # Persistent login protection. Keep these names stable for the later
        # administrator policy API; invalid values fail startup instead of silently
        # weakening account/IP protections.
        self.login_account_failure_limit = self._config.getint(
            "security", "login_account_failure_limit", fallback=5
        )
        self.login_account_lock_seconds = self._config.getint(
            "security", "login_account_lock_seconds", fallback=900
        )
        self.login_ip_attempt_limit = self._config.getint(
            "security", "login_ip_attempt_limit", fallback=10
        )
        self.login_ip_window_seconds = self._config.getint(
            "security", "login_ip_window_seconds", fallback=60
        )
        self.session_lifetime_seconds = self._config.getint(
            "security", "session_lifetime_seconds", fallback=43200
        )
        self.session_idle_seconds = self._config.getint(
            "security", "session_idle_seconds", fallback=1800
        )
        self.session_touch_seconds = self._config.getint(
            "security", "session_touch_seconds", fallback=60
        )
        self.login_security_retention_seconds = self._config.getint(
            "security", "login_security_retention_seconds", fallback=2592000
        )
        self.login_security_prune_batch_size = self._config.getint(
            "security", "login_security_prune_batch_size", fallback=500
        )
        login_bounds = (
            ("login_account_failure_limit", 3, 20),
            ("login_account_lock_seconds", 60, 86400),
            ("login_ip_attempt_limit", 3, 100),
            ("login_ip_window_seconds", 10, 3600),
            ("session_lifetime_seconds", 3600, 604800),
            ("session_idle_seconds", 300, 86400),
            ("session_touch_seconds", 10, 3600),
            ("login_security_retention_seconds", 3600, 31536000),
            ("login_security_prune_batch_size", 1, 5000),
        )
        for name, lower, upper in login_bounds:
            if not lower <= getattr(self, name) <= upper:
                raise ValueError(f"{name} must be between {lower} and {upper}")
        validate_security_policy_values(security_policy_values(self))
        self.registration_enabled = self._config.getboolean("security", "registration_enabled", fallback=True)
        self.login_access_rules = LoginAccessRules(**{
            key: json.loads(self._config.get("login_access", key, fallback="[]"))
            for key in LoginAccessRules.__dataclass_fields__
        })

        self.scheduled_backup_enabled = self._config.getboolean("backup", "enabled", fallback=False)
        self.scheduled_backup_hour = self._config.getint("backup", "hour", fallback=3)
        self.backup_retention_days = self._config.getint("backup", "retention_days", fallback=7)
        if not 0 <= self.scheduled_backup_hour <= 23 or not 1 <= self.backup_retention_days <= 90:
            raise ValueError("invalid scheduled backup window")

        # --- 服务 ---
        self.host: str = self._config.get("server", "host", fallback="0.0.0.0")
        self.port: int = self._config.getint("server", "port", fallback=8080)

        # 独立浏览器源：平台端口绝不提供微应用内容。
        self.app_gateway_port = self._config.getint('server', 'app_gateway_port', fallback=8081)
        self.app_gateway_origin = self._config.get('server', 'app_gateway_origin', fallback='')
        if not 1 <= self.app_gateway_port <= 65535 or self.app_gateway_port == self.port:
            raise ValueError('app_gateway_port must be a distinct valid port')

        # --- 日志 ---
        self.log_max_bytes: int = self._config.getint(
            "logging", "max_bytes", fallback=50 * 1024 * 1024
        )
        self.log_backup_days: int = self._config.getint(
            "logging", "backup_days", fallback=15
        )

        # --- Secret Key（首次启动自动生成并持久化） ---
        if prepared:
            # Deployment staging already created all state; importing a candidate is read-only.
            self.secret_key = self._config.get('server', 'secret_key', fallback='')
            if not self.secret_key or self.secret_key in ('microcapsule-dev-key', 'microcapsule-secret-key-change-in-production'):
                raise RuntimeError('Prepared Docker server secret is missing')
        else:
            self.secret_key: str = self._ensure_secret_key()

        # 确保目录存在
        if not prepared:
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
        except Exception:
            # 写入失败时仍使用内存密钥，但必须明确告警：重启后密钥变化会使所有登录态失效
            import logging
            logging.getLogger("microcapsule.config").warning(
                "无法持久化登录密钥：重启后所有用户登录态将失效，"
                "请确认配置文件对运行用户可写",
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
