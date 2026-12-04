"""
核心修复逻辑的聚焦测试（纯标准库实现，通过模块桩绕开 FastAPI/SQLAlchemy 依赖）。

运行: python3 tests/test_fixes.py
"""
import io
import base64
import copy
import datetime
import hashlib
import hmac
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import types
import unittest
import zipfile
import importlib.util
from unittest import mock


def _install_stub(name, obj=None):
    """向 sys.modules 注入桩模块，避免导入真实第三方依赖"""
    sys.modules[name] = obj if obj is not None else types.ModuleType(name)


def _stub_third_party():
    """为依赖 FastAPI/SQLAlchemy/jose 的模块建立最小桩"""
    fastapi = types.ModuleType("fastapi")
    class HTTPException(Exception):
        def __init__(self, *args, status_code=500, detail="", headers=None):
            super().__init__(*args)
            self.status_code = status_code
            self.detail = detail
            self.headers = headers or {}
    fastapi.HTTPException = HTTPException
    fastapi.status = types.SimpleNamespace(
        HTTP_401_UNAUTHORIZED=401,
        HTTP_403_FORBIDDEN=403,
        HTTP_400_BAD_REQUEST=400,
        HTTP_429_TOO_MANY_REQUESTS=429,
    )
    fastapi.Depends = lambda x: x
    fastapi.Request = object
    fastapi.File = lambda *a, **k: None
    fastapi.Form = lambda *a, **k: None
    fastapi.UploadFile = object
    fastapi.APIRouter = lambda *a, **k: type("Router", (), {
        "get": lambda *a, **k: (lambda f: f),
        "post": lambda *a, **k: (lambda f: f),
        "put": lambda *a, **k: (lambda f: f),
        "delete": lambda *a, **k: (lambda f: f),
    })()
    _install_stub("fastapi", fastapi)

    fastapi_security = types.ModuleType("fastapi.security")
    fastapi_security.HTTPBearer = lambda *a, **k: None
    fastapi_security.HTTPAuthorizationCredentials = object
    _install_stub("fastapi.security", fastapi_security)

    jose = types.ModuleType("jose")

    class JWTError(Exception):
        pass
    jose.JWTError = JWTError
    jose.jwt = types.ModuleType("jose.jwt")

    def _b64url(data):
        return base64.urlsafe_b64encode(data).rstrip(b"=").decode()

    def _unb64url(s):
        return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))

    def _sign(msg, key):
        return hmac.new(key.encode(), msg, hashlib.sha256).digest()

    def _encode(payload, key, algorithm="HS256"):
        header = {"alg": "HS256", "typ": "JWT"}
        def _default(o):
            if isinstance(o, datetime.datetime):
                return int(o.timestamp())
            raise TypeError(f"not serializable: {o!r}")
        seg1 = _b64url(json.dumps(header, separators=(",", ":")).encode())
        seg2 = _b64url(json.dumps(payload, separators=(",", ":"), default=_default).encode())
        sig = _b64url(_sign(f"{seg1}.{seg2}".encode(), key))
        return f"{seg1}.{seg2}.{sig}"

    def _decode(token, key, algorithms=None):
        parts = token.split(".")
        if len(parts) != 3:
            raise JWTError("bad token")
        msg = f"{parts[0]}.{parts[1]}".encode()
        expected = _b64url(_sign(msg, key))
        if not hmac.compare_digest(parts[2], expected):
            raise JWTError("bad signature")
        payload = json.loads(_unb64url(parts[1]))
        if payload.get("exp") and payload["exp"] < time.time():
            raise JWTError("expired")
        return payload

    jose.jwt.encode = _encode
    jose.jwt.decode = _decode
    _install_stub("jose", jose)
    _install_stub("jose.jwt", jose.jwt)

    orm = types.ModuleType("sqlalchemy.orm")
    orm.Session = object
    orm.sessionmaker = lambda *a, **k: object
    class Mapped:
        def __class_getitem__(cls, item):
            return cls
    orm.Mapped = Mapped
    orm.mapped_column = lambda *args, **kwargs: None
    sqlalchemy = types.ModuleType("sqlalchemy")
    sqlalchemy.orm = orm
    def unexpected_update(table):
        raise AssertionError('Docker database mutations require the real SQLite lifecycle suite')
    sqlalchemy.update = unexpected_update
    sqlalchemy.ForeignKey = lambda *args, **kwargs: None
    sqlalchemy.or_ = lambda *args, **kwargs: None
    sqlalchemy.String = lambda *args, **kwargs: None
    sqlalchemy.Integer = object
    sqlalchemy.Float = object
    sqlalchemy.DateTime = lambda *args, **kwargs: None
    sqlalchemy.Index = lambda *args, **kwargs: None
    sqlalchemy.func = types.SimpleNamespace(now=lambda: None)
    sqlalchemy.Text = object
    sqlalchemy.Boolean = object
    sqlalchemy.Enum = lambda *args, **kwargs: None
    _install_stub("sqlalchemy", sqlalchemy)
    _install_stub("sqlalchemy.orm", orm)

    pydantic = types.ModuleType("pydantic")
    pydantic.BaseModel = type("BaseModel", (), {"__init__": lambda self, **kw: None})
    _install_stub("pydantic", pydantic)

    # 应用内部桩
    app_config = types.ModuleType("app.config")
    app_config.settings = types.SimpleNamespace(
        apps_dir=tempfile.gettempdir(),
        logs_dir=tempfile.gettempdir(),
        uploads_dir=tempfile.gettempdir(),
        data_dir=tempfile.gettempdir(),
        docker_enabled=False,
        default_max_memory_mb=2048,
        default_max_cpu_time_s=300,
        static_scan_enabled=True,
        secret_key="test-secret",
        log_max_bytes=100,
        log_backup_days=30,
    )
    _install_stub("app.config", app_config)

    app_database = types.ModuleType("app.database")
    app_database.Base = type("Base", (), {})
    app_database.get_db = lambda: None
    app_database.engine = None
    app_database.utcnow = lambda: None
    app_database.to_cst = lambda x: x
    _install_stub("app.database", app_database)

    app_models_user = types.ModuleType("app.models.user")
    app_models_user.User = object
    _install_stub("app.models.user", app_models_user)

    app_models_app = types.ModuleType("app.models.app")
    app_models_app.MicroApp = object
    app_models_app.AppLog = object
    app_models_app.AppUploadRecord = object
    app_models_app.AppAccessGrant = object
    app_models_app.AppLaunchTicket = object
    _install_stub("app.models.app", app_models_app)

    app_models_task = types.ModuleType("app.models.task")
    app_models_task.ScheduledTask = object
    _install_stub("app.models.task", app_models_task)

    app_models_upgrade = types.ModuleType("app.models.upgrade")
    app_models_upgrade.PlatformUpgrade = object
    _install_stub("app.models.upgrade", app_models_upgrade)


_stub_third_party()

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import jose  # noqa: E402 (桩模块)
from fastapi import HTTPException  # noqa: E402 (桩模块)

from app.api.common import (  # noqa: E402
    clamp_page,
    safe_archive_name,
    is_within,
    strip_internal_cookie,
)
from app.services.scheduler import _field_matches, _match_cron  # noqa: E402
from app.services.auth import (  # noqa: E402
    validate_password,
    validate_username,
    create_app_access_token,
    get_user_info_from_token,
    get_current_user,
    APP_TOKEN_TYP,
    APP_TOKEN_TTL_SECONDS,
)
from app.services.sandbox import (  # noqa: E402
    MicroAppSandbox,
    SandboxError,
    APP_ID_RE,
    check_zip_limits,
    build_seccomp_filter,
    build_run_command,
    build_bwrap_command,
    parse_cgroup_path,
    SECCOMP_BLOCKED_X86_64,
    SECCOMP_RET_ALLOW,
)
from app.services.container_bundle import (  # noqa: E402
    ContainerBundleError,
    extract_container_image,
    validate_container_bundle,
)
from app.services.app_lifecycle import (  # noqa: E402
    get_app_runtime_logs,
    get_app_runtime_status,
    remove_app_runtime,
    recover_app_runtime,
    restart_app_runtime,
    start_app_runtime,
    stop_app_runtime,
)


class TestClampPage(unittest.TestCase):
    def test_clamps(self):
        self.assertEqual(clamp_page(0, 20), (1, 20))
        self.assertEqual(clamp_page(1, -1), (1, 1))
        self.assertEqual(clamp_page(1, 9999), (1, 100))
        self.assertEqual(clamp_page("abc", "xyz"), (1, 20))
        self.assertEqual(clamp_page(2, 50), (2, 50))


class TestCookieFilter(unittest.TestCase):
    def test_strip_internal_cookie(self):
        self.assertEqual(
            strip_internal_cookie("microcapsule_token=abc; session=xyz; other=1"),
            "session=xyz; other=1",
        )
        self.assertEqual(strip_internal_cookie("microcapsule_token=abc"), "")
        self.assertEqual(strip_internal_cookie("MICROCAPSULE_TOKEN=x; a=1"), "a=1")
        self.assertEqual(
            strip_internal_cookie("a=1; microcapsule_token=z; b=2"), "a=1; b=2"
        )
        self.assertEqual(strip_internal_cookie(""), "")
        self.assertEqual(strip_internal_cookie("app_cookie=1"), "app_cookie=1")


class TestHealthcheck(unittest.TestCase):
    def test_detect_port(self):
        from tools.healthcheck import detect_port
        port = detect_port()
        self.assertIsInstance(port, int)
        self.assertGreater(port, 0)


class TestRateLimit(unittest.TestCase):
    def test_block_and_reset(self):
        from app.services.auth import rate_limit_allowed, rate_limit_record
        key = f"ratelimit-{os.getpid()}-{time.time()}"
        for _ in range(5):
            rate_limit_record(key)
        self.assertFalse(rate_limit_allowed(key))
        rate_limit_record(key, reset=True)
        self.assertTrue(rate_limit_allowed(key))


class TestSnapshotWalk(unittest.TestCase):
    def test_walk_excludes_runtime_and_caches(self):
        from app.api.common import walk_project_entries
        root = tempfile.mkdtemp()
        try:
            os.makedirs(os.path.join(root, "app", "__pycache__"))
            os.makedirs(os.path.join(root, "apps", "demo", "venv", "lib"))
            os.makedirs(os.path.join(root, "logs"))
            with open(os.path.join(root, "app", "main.py"), "w") as f:
                f.write("x")
            with open(os.path.join(root, "app", "__pycache__", "m.pyc"), "w") as f:
                f.write("x")
            with open(os.path.join(root, "apps", "demo", "main.py"), "w") as f:
                f.write("x")
            with open(os.path.join(root, "apps", "demo", "venv", "lib", "a.py"), "w") as f:
                f.write("x")
            with open(os.path.join(root, "logs", "platform.log"), "w") as f:
                f.write("x")
            with open(os.path.join(root, "config.ini"), "w") as f:
                f.write("x")
            with open(os.path.join(root, ".gitignore"), "w") as f:
                f.write("x")
            with open(os.path.join(root, "README.md"), "w") as f:
                f.write("x")

            skip = {"__pycache__", "venv", "apps", "logs", "data", "config.ini"}
            arcs = {a for a, _ in walk_project_entries(root, skip)}
            self.assertIn("app/main.py", arcs)
            self.assertIn("README.md", arcs)
            self.assertNotIn("apps/demo/main.py", arcs)
            self.assertNotIn("apps/demo/venv/lib/a.py", arcs)
            self.assertNotIn("logs/platform.log", arcs)
            self.assertNotIn("config.ini", arcs)
            self.assertNotIn("app/__pycache__/m.pyc", arcs)
            self.assertNotIn(".gitignore", arcs)
        finally:
            shutil.rmtree(root, ignore_errors=True)


class TestMemoryHelpers(unittest.TestCase):
    def test_parse_proc_statm(self):
        from app.api.common import _parse_proc_statm
        # 格式: size resident shared text lib data dt  (单位: 页)
        self.assertEqual(
            _parse_proc_statm("100 200 300 400 500 600 700"),
            200 * os.sysconf("SC_PAGE_SIZE") // 1024,
        )
        self.assertEqual(_parse_proc_statm("garbage"), 0)
        self.assertEqual(_parse_proc_statm(""), 0)
        self.assertEqual(_parse_proc_statm("100"), 0)  # 字段不足


class TestOCIPersistence(unittest.TestCase):
    def test_app_to_dict_includes_oci_fields(self):
        stub = sys.modules.pop("app.models.app")
        try:
            from app.models.app import MicroApp
            app = object.__new__(MicroApp)
            app.id = 1
            app.app_id = "demo"
            app.name = "Demo"
            app.version = "1.0.0"
            app.description = ""
            app.owner_id = 1
            app.status = "stopped"
            app.max_memory_mb = 512
            app.max_cpu_time_s = 300
            app.pid = -1
            app.port = 0
            app.runtime_config = "{}"
            app.runtime_env = ""
            app.created_at = None
            app.updated_at = None
            app.runtime_type = "oci"
            app.image_ref = "localhost/demo:1.0.0"
            app.container_id = "abc"
            app.container_port = 8080
            app.max_cpu = 1.0
            result = app.to_dict()
        finally:
            sys.modules["app.models.app"] = stub

        self.assertEqual(result["runtime_type"], "oci")
        self.assertEqual(result["image_ref"], "localhost/demo:1.0.0")
        self.assertEqual(result["container_id"], "abc")
        self.assertEqual(result["container_port"], 8080)
        self.assertEqual(result["max_cpu"], 1.0)

    def test_settings_read_container_configuration(self):
        module_path = os.path.join(
            os.path.dirname(__file__), "..", "app", "config.py"
        )
        spec = importlib.util.spec_from_file_location("oci_config_under_test", module_path)
        module = importlib.util.module_from_spec(spec)
        config_dir = tempfile.mkdtemp()
        config_path = os.path.join(config_dir, "config.ini")
        try:
            with open(config_path, "w") as config_file:
                config_file.write("[server]\nsecret_key = configured-test-key\n\n"
                                  "[containers]\nenabled = false\nbinary = podman\n"
                                  "upload_max_bytes = 1024\npids_limit = 64\n"
                                  "startup_timeout_s = 12\n")
            with mock.patch.dict(os.environ, {"MICROCAPSULE_CONFIG_FILE": config_path}):
                spec.loader.exec_module(module)
            settings = module.settings
            self.assertFalse(settings.containers_enabled)
            self.assertEqual(settings.container_binary, "podman")
            self.assertEqual(settings.container_upload_max_bytes, 1024)
            self.assertEqual(settings.container_pids_limit, 64)
            self.assertEqual(settings.container_startup_timeout_s, 12)
        finally:
            shutil.rmtree(config_dir, ignore_errors=True)


class TestArchiveSafety(unittest.TestCase):
    def test_safe_archive_name(self):
        self.assertEqual(safe_archive_name("app/main.py"), "app/main.py")
        self.assertIsNone(safe_archive_name("../evil.py"))
        self.assertIsNone(safe_archive_name("../../etc/passwd"))
        self.assertIsNone(safe_archive_name("/abs/path"))
        self.assertIsNone(safe_archive_name("C:/windows"))
        self.assertIsNone(safe_archive_name("..\\..\\evil"))

    def test_is_within(self):
        base = "/opt/microcapsule"
        self.assertTrue(is_within(base, "/opt/microcapsule/app/main.py"))
        self.assertTrue(is_within(base, "/opt/microcapsule"))
        self.assertFalse(is_within(base, "/opt/microcapsule2/evil.py"))
        self.assertFalse(is_within(base, "/opt/other"))


class TestCron(unittest.TestCase):
    def test_field_matches(self):
        self.assertTrue(_field_matches("*", 5, 0, 59))
        self.assertTrue(_field_matches("5,15", 5, 0, 59))
        self.assertTrue(_field_matches("10-20", 15, 0, 59))
        self.assertFalse(_field_matches("5,15", 6, 0, 59))
        self.assertFalse(_field_matches("10-20", 25, 0, 59))
        self.assertFalse(_field_matches("99", 5, 0, 59))

    def test_match_cron(self):
        import datetime
        now = datetime.datetime(2026, 8, 2, 9, 30)  # Sunday (weekday=6)
        self.assertTrue(_match_cron(now, "30", "9", "*"))
        self.assertTrue(_match_cron(now, "30", "9", "0,6"))
        self.assertTrue(_match_cron(now, "0,30", "8-10", "5-6"))
        self.assertFalse(_match_cron(now, "0", "9", "*"))
        self.assertFalse(_match_cron(now, "30", "10", "*"))


class TestPasswordAndUsername(unittest.TestCase):
    def test_password(self):
        self.assertIsNone(validate_password("abc123"))
        self.assertIsNotNone(validate_password("12345"))
        self.assertIsNotNone(validate_password(""))
        self.assertIsNotNone(validate_password("a" * 73))
        self.assertIsNotNone(validate_password("长" * 30))  # 90 字节 → 拒绝

    def test_username(self):
        self.assertIsNone(validate_username("abc_123"))
        self.assertIsNotNone(validate_username("ab"))
        self.assertIsNotNone(validate_username("a b"))
        self.assertIsNotNone(validate_username("a" * 33))
        self.assertIsNotNone(validate_username("../evil"))


class TestAppToken(unittest.TestCase):
    def test_scoped_token_and_rejection(self):
        info = {"id": 7, "username": "dev1", "role": "developer", "password_version": 2}
        token = create_app_access_token(info, "myapp")

        # 载荷含用户身份/角色，并限定目标应用、短期过期
        payload = jose.jwt.decode(token, "test-secret")
        self.assertEqual(payload["typ"], APP_TOKEN_TYP)
        self.assertEqual(payload["sub"], "7")
        self.assertEqual(payload["username"], "dev1")
        self.assertEqual(payload["role"], "developer")
        self.assertEqual(payload["app_id"], "myapp")
        self.assertGreater(payload["exp"] - time.time(), APP_TOKEN_TTL_SECONDS - 60)

        # 应用令牌不能被当作平台身份
        self.assertIsNone(get_user_info_from_token(token))

        # 平台 API 鉴权必须拒绝应用令牌
        creds = types.SimpleNamespace(credentials=token)
        with self.assertRaises(HTTPException) as cm:
            get_current_user(creds, None)
        self.assertEqual(cm.exception.status_code, 401)


class TestZipValidation(unittest.TestCase):
    def _make_zip(self, config: dict, include_main=True):
        fd, path = tempfile.mkstemp(suffix=".zip")
        os.close(fd)
        with zipfile.ZipFile(path, "w") as zf:
            zf.writestr("config.json", __import__("json").dumps(config))
            if include_main:
                zf.writestr("main.py", "def run():\n    pass\n")
        return path

    def test_app_id_re(self):
        self.assertTrue(APP_ID_RE.match("my_app-1"))
        self.assertIsNone(APP_ID_RE.match("../evil"))
        self.assertIsNone(APP_ID_RE.match("a" * 65))
        self.assertIsNone(APP_ID_RE.match("-lead"))

    def test_valid_zip(self):
        p = self._make_zip({"app_id": "ok-app", "name": "OK", "version": "1.0.0"})
        try:
            cfg = MicroAppSandbox.validate_zip_structure(p)
            self.assertEqual(cfg["app_id"], "ok-app")
        finally:
            os.remove(p)

    def test_bad_app_id_rejected(self):
        p = self._make_zip({"app_id": "../evil"})
        try:
            with self.assertRaises(SandboxError):
                MicroAppSandbox.validate_zip_structure(p)
        finally:
            os.remove(p)

    def test_bad_memory_rejected(self):
        p = self._make_zip({"app_id": "ok", "max_memory_mb": -1})
        try:
            with self.assertRaises(SandboxError):
                MicroAppSandbox.validate_zip_structure(p)
        finally:
            os.remove(p)

    def test_bad_cpu_time_rejected(self):
        p = self._make_zip({"app_id": "ok", "max_cpu_time_s": 5})
        try:
            with self.assertRaises(SandboxError):
                MicroAppSandbox.validate_zip_structure(p)
        finally:
            os.remove(p)

    def test_valid_cpu_time_accepted(self):
        p = self._make_zip({"app_id": "ok", "max_cpu_time_s": 600})
        try:
            cfg = MicroAppSandbox.validate_zip_structure(p)
            self.assertEqual(cfg["max_cpu_time_s"], 600)
        finally:
            os.remove(p)

    def test_missing_main_rejected(self):
        p = self._make_zip({"app_id": "ok"}, include_main=False)
        try:
            with self.assertRaises(SandboxError):
                MicroAppSandbox.validate_zip_structure(p)
        finally:
            os.remove(p)

    def test_not_a_zip_rejected(self):
        fd, path = tempfile.mkstemp(suffix=".zip")
        os.close(fd)
        with open(path, "wb") as f:
            f.write(b"this is not a zip")
        try:
            with self.assertRaises(SandboxError):
                MicroAppSandbox.validate_zip_structure(path)
        finally:
            os.remove(path)


class TestZipLimits(unittest.TestCase):
    def _infos(self, specs):
        return [
            types.SimpleNamespace(file_size=s, compress_size=c, filename=n)
            for (s, c, n) in specs
        ]

    def test_ok(self):
        check_zip_limits(self._infos([(1000, 500, "ok.py")]))

    def test_too_many_files(self):
        infos = self._infos([(10, 10, f"f{i}.py") for i in range(5001)])
        with self.assertRaises(SandboxError):
            check_zip_limits(infos)

    def test_high_ratio(self):
        infos = self._infos([(10_000_000, 10, "bomb.bin")])
        with self.assertRaises(SandboxError):
            check_zip_limits(infos)

    def test_total_too_large(self):
        infos = self._infos([(600 * 1024 * 1024, 600 * 1024 * 1024, "big.bin")])
        with self.assertRaises(SandboxError):
            check_zip_limits(infos)


class TestContainerBundle(unittest.TestCase):
    """OCI bundle validation must complete before any archive is extracted."""

    def setUp(self):
        self._paths = []
        self._dirs = []

    def tearDown(self):
        for path in self._paths:
            if os.path.exists(path):
                os.remove(path)
        for directory in self._dirs:
            shutil.rmtree(directory, ignore_errors=True)

    def valid_config(self, **overrides):
        config = {
            "app_id": "demo",
            "name": "Demo",
            "version": "1.0.0",
            "runtime": "oci",
            "image": "localhost/demo:1.0.0",
            "container_port": 8080,
            "max_memory_mb": 512,
            "max_cpu": 1.0,
            "read_only": True,
        }
        config.update(overrides)
        return config

    def _raw_zip(self, members, compression=zipfile.ZIP_STORED):
        fd, path = tempfile.mkstemp(suffix=".zip")
        os.close(fd)
        self._paths.append(path)
        with zipfile.ZipFile(path, "w", compression=compression) as zf:
            for name, data in members.items():
                zf.writestr(name, data)
        return path

    def _bundle(self, config, image, extra=None):
        members = {
            "config.json": json.dumps(config).encode("utf-8"),
            "image.tar": image,
        }
        members.update(extra or {})
        return self._raw_zip(members)

    def test_valid_bundle(self):
        path = self._bundle(self.valid_config(), b"oci archive")
        config = validate_container_bundle(path)
        self.assertEqual(config.app_id, "demo")
        self.assertEqual(config.container_port, 8080)
        self.assertEqual(config.description, "")

    def test_rejects_extra_member(self):
        path = self._bundle(self.valid_config(), b"image", extra={"evil.sh": b"x"})
        with self.assertRaisesRegex(ContainerBundleError, "config.json.*image.tar"):
            validate_container_bundle(path)

    def test_rejects_path_traversal(self):
        path = self._raw_zip({"config.json": b"{}", "../image.tar": b"x"})
        with self.assertRaises(ContainerBundleError):
            validate_container_bundle(path)

    def test_rejects_invalid_image_reference(self):
        config = self.valid_config(image="demo;touch /tmp/pwned")
        with self.assertRaisesRegex(ContainerBundleError, "image"):
            validate_container_bundle(self._bundle(config, b"x"))

    def test_rejects_missing_members(self):
        for members in (
            {"config.json": json.dumps(self.valid_config()).encode("utf-8")},
            {"image.tar": b"image"},
        ):
            with self.subTest(members=tuple(members)):
                with self.assertRaisesRegex(ContainerBundleError, "config.json.*image.tar"):
                    validate_container_bundle(self._raw_zip(members))

    def test_rejects_symlink_member(self):
        fd, path = tempfile.mkstemp(suffix=".zip")
        os.close(fd)
        self._paths.append(path)
        with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_STORED) as zf:
            zf.writestr("config.json", json.dumps(self.valid_config()).encode("utf-8"))
            image = zipfile.ZipInfo("image.tar")
            image.external_attr = 0o120777 << 16
            zf.writestr(image, b"target")
        with self.assertRaisesRegex(ContainerBundleError, "symlink"):
            validate_container_bundle(path)

    def test_rejects_non_oci_runtime(self):
        with self.assertRaisesRegex(ContainerBundleError, "runtime"):
            validate_container_bundle(self._bundle(self.valid_config(runtime="python"), b"x"))

    def test_rejects_out_of_range_ports(self):
        for port in (0, 65536):
            with self.subTest(port=port):
                with self.assertRaisesRegex(ContainerBundleError, "container_port"):
                    validate_container_bundle(self._bundle(self.valid_config(container_port=port), b"x"))

    def test_rejects_out_of_range_memory(self):
        for memory_mb in (63, 32769):
            with self.subTest(memory_mb=memory_mb):
                with self.assertRaisesRegex(ContainerBundleError, "max_memory_mb"):
                    validate_container_bundle(self._bundle(self.valid_config(max_memory_mb=memory_mb), b"x"))

    def test_rejects_out_of_range_cpu(self):
        for max_cpu in (0.09, 64.1):
            with self.subTest(max_cpu=max_cpu):
                with self.assertRaisesRegex(ContainerBundleError, "max_cpu"):
                    validate_container_bundle(self._bundle(self.valid_config(max_cpu=max_cpu), b"x"))

    def test_rejects_non_finite_cpu(self):
        with self.assertRaises(ContainerBundleError):
            validate_container_bundle(
                self._bundle(self.valid_config(max_cpu=float("nan")), b"x")
            )

    def test_rejects_malformed_json(self):
        path = self._raw_zip({"config.json": b"{", "image.tar": b"image"})
        with self.assertRaisesRegex(ContainerBundleError, "config.json"):
            validate_container_bundle(path)

    def test_rejects_excessive_file_count(self):
        extra = {f"extra-{index}": b"x" for index in range(4999)}
        with self.assertRaisesRegex(ContainerBundleError, "file count"):
            validate_container_bundle(self._bundle(self.valid_config(), b"image", extra))

    def test_rejects_excessive_total_size(self):
        path = self._bundle(self.valid_config(), b"image")
        with zipfile.ZipFile(path) as zf:
            infos = zf.infolist()
        inflated_image = copy.copy(infos[1])
        inflated_image.file_size = 513 * 1024 * 1024
        inflated_image.compress_size = 513 * 1024 * 1024
        infos[1] = inflated_image
        with mock.patch("app.services.container_bundle.zipfile.ZipFile.infolist", return_value=infos):
            with self.assertRaisesRegex(ContainerBundleError, "total size"):
                validate_container_bundle(path)

    def test_rejects_excessive_compression_ratio(self):
        path = self._raw_zip(
            {
                "config.json": json.dumps(self.valid_config()).encode("utf-8"),
                "image.tar": b"0" * (2 * 1024 * 1024),
            },
            compression=zipfile.ZIP_DEFLATED,
        )
        with self.assertRaisesRegex(ContainerBundleError, "compression ratio"):
            validate_container_bundle(path)

    def test_extracts_image_atomically(self):
        path = self._bundle(self.valid_config(), b"oci archive")
        target_dir = tempfile.mkdtemp()
        self._dirs.append(target_dir)
        target = os.path.join(target_dir, "image.tar")
        with open(target, "wb") as output:
            output.write(b"old image")
        extract_container_image(path, target)
        with open(target, "rb") as output:
            self.assertEqual(output.read(), b"oci archive")


class RecordingRunner:
    """Small subprocess.run double which preserves exact command invocations."""

    def __init__(self, stdout="", stderr="", returncode=0, sequence=None):
        self.calls = []
        self.options = []
        self._default = types.SimpleNamespace(
            stdout=stdout, stderr=stderr, returncode=returncode
        )
        self._sequence = list(sequence or [])

    def __call__(self, command, **kwargs):
        self.calls.append(command)
        self.options.append(kwargs)
        result = self._sequence.pop(0) if self._sequence else self._default
        if isinstance(result, BaseException):
            raise result
        return result


def podman_ok(stdout="", stderr=""):
    return types.SimpleNamespace(stdout=stdout, stderr=stderr, returncode=0)


def podman_fail(stderr="failure"):
    return types.SimpleNamespace(stdout="", stderr=stderr, returncode=1)


def fake_oci_app(**overrides):
    values = {
        "app_id": "demo",
        "image_ref": "localhost/demo:1.0.0",
        "container_id": "container-id",
        "container_port": 8080,
        "max_memory_mb": 512,
        "max_cpu": 1.0,
    }
    values.update(overrides)
    return types.SimpleNamespace(**values)


class TestPodmanRuntime(unittest.TestCase):
    def _runtime(self, runner):
        from app.services.container_runtime import PodmanRuntime
        return PodmanRuntime(binary="/usr/bin/podman", runner=runner)

    def _inspect(self, state=None, labels=None, port="5012", name="/mc-demo"):
        state = state or {"Running": True}
        payload = {
            "Id": "container-id",
            "Name": name,
            "State": state,
            "Config": {"Labels": labels or {
                "io.microcapsule.managed": "true",
                "io.microcapsule.app-id": "demo",
            }},
            "NetworkSettings": {"Ports": {"8080/tcp": [{
                "HostIp": "127.0.0.1", "HostPort": port,
            }]}},
        }
        return podman_ok(json.dumps([payload]))

    def test_start_uses_safe_flags_and_loopback_port(self):
        runner = RecordingRunner(stdout="container-id\n")
        app = fake_oci_app()
        self.assertFalse(hasattr(app, "read_only"))
        cid = self._runtime(runner).start(app, 5012)
        command = runner.calls[-1]
        self.assertEqual(cid, "container-id")
        self.assertIn("--cap-drop=all", command)
        self.assertIn("--security-opt=no-new-privileges", command)
        self.assertIn("127.0.0.1:5012:8080", command)
        self.assertIn("io.microcapsule.managed=true", command)
        self.assertIn("io.microcapsule.app-id=demo", command)
        self.assertIn("mc-demo", command)
        self.assertIn("--read-only", command)
        self.assertIn("APP_HOST=0.0.0.0", command)
        self.assertIn("APP_PORT=8080", command)
        self.assertEqual(command[command.index("APP_HOST=0.0.0.0") - 1], "--env")
        self.assertEqual(command[command.index("APP_PORT=8080") - 1], "--env")
        self.assertNotIn("--privileged", command)
        self.assertNotIn("--network=host", command)
        self.assertNotIn("--volume", command)
        self.assertNotIn("--mount", command)
        self.assertEqual(runner.options[-1], {
            "capture_output": True, "text": True, "timeout": 30,
            "check": False, "shell": False,
        })

    def test_start_rejects_invalid_identity_and_ports(self):
        from app.services.container_runtime import ContainerRuntimeError
        runner = RecordingRunner(stdout="container-id\n")
        runtime = self._runtime(runner)
        with self.assertRaises(ContainerRuntimeError):
            runtime.start(fake_oci_app(app_id="demo;bad"), 5012)
        with self.assertRaises(ContainerRuntimeError):
            runtime.start(fake_oci_app(image_ref="--privileged"), 5012)
        with self.assertRaises(ContainerRuntimeError):
            runtime.start(fake_oci_app(), 0)
        self.assertEqual(runner.calls, [])

    def test_import_loads_then_inspects_expected_reference(self):
        runner = RecordingRunner(sequence=[
            podman_ok("Loaded image"),
            podman_ok(json.dumps({"RepoTags": ["localhost/demo:1.0.0"]})),
        ])
        self._runtime(runner).import_image("/tmp/image.tar", "localhost/demo:1.0.0")
        self.assertEqual(runner.calls[0][1:3], ["load", "--input"])
        self.assertEqual(runner.calls[1][1:3], ["image", "inspect"])

    def test_import_never_pulls_missing_image(self):
        from app.services.container_runtime import ContainerRuntimeError
        runner = RecordingRunner(sequence=[podman_ok("Loaded image"), podman_fail("missing")])
        with self.assertRaises(ContainerRuntimeError):
            self._runtime(runner).import_image("/tmp/image.tar", "localhost/missing:1")
        self.assertFalse(any("pull" in command for command in runner.calls))

    def test_import_rejects_digest_or_reference_mismatch(self):
        from app.services.container_runtime import ContainerRuntimeError
        runner = RecordingRunner(sequence=[
            podman_ok("Loaded image"),
            podman_ok(json.dumps({"RepoDigests": ["localhost/demo@sha256:" + "a" * 64]})),
        ])
        with self.assertRaisesRegex(ContainerRuntimeError, "reference"):
            self._runtime(runner).import_image(
                "/tmp/image.tar", "localhost/demo@sha256:" + "b" * 64
            )

    def test_nonzero_stderr_is_truncated(self):
        from app.services.container_runtime import ContainerRuntimeError
        runner = RecordingRunner(
            returncode=1,
            stderr="discard-me-" * 120 + "keep-" * 220 + "final-detail",
        )
        with self.assertRaises(ContainerRuntimeError) as caught:
            self._runtime(runner).logs(fake_oci_app(), 10)
        message = str(caught.exception)
        self.assertIn("final-detail", message)
        self.assertNotIn("discard-me-", message)

    def test_timeout_and_missing_binary_are_runtime_errors(self):
        from app.services.container_runtime import ContainerRuntimeError
        timeout_runner = RecordingRunner(sequence=[subprocess.TimeoutExpired("podman", 30)])
        with self.assertRaises(ContainerRuntimeError):
            self._runtime(timeout_runner).logs(fake_oci_app(), 10)
        missing_runner = RecordingRunner(sequence=[FileNotFoundError()])
        with self.assertRaises(ContainerRuntimeError):
            self._runtime(missing_runner).logs(fake_oci_app(), 10)

    def test_available_returns_false_when_binary_is_absent(self):
        runtime = self._runtime(RecordingRunner(sequence=[FileNotFoundError()]))
        self.assertFalse(runtime.available())

    def test_stop_and_remove_require_management_labels(self):
        from app.services.container_runtime import ContainerRuntimeError
        runner = RecordingRunner(sequence=[self._inspect(labels={"unmanaged": "yes"})])
        runtime = self._runtime(runner)
        with self.assertRaises(ContainerRuntimeError):
            runtime.stop(fake_oci_app())
        self.assertFalse(any("stop" in command for command in runner.calls))

        runner = RecordingRunner(sequence=[self._inspect(labels={
            "io.microcapsule.managed": "true",
            "io.microcapsule.app-id": "another-app",
        })])
        runtime = self._runtime(runner)
        with self.assertRaises(ContainerRuntimeError):
            runtime.remove(fake_oci_app())
        self.assertFalse(any("rm" in command for command in runner.calls))

    def test_stop_and_remove_require_expected_container_name(self):
        from app.services.container_runtime import ContainerRuntimeError
        for operation in ("stop", "remove"):
            with self.subTest(operation=operation):
                runner = RecordingRunner(sequence=[self._inspect(name="/mc-other")])
                runtime = self._runtime(runner)
                with self.assertRaisesRegex(ContainerRuntimeError, "container name"):
                    getattr(runtime, operation)(fake_oci_app())
                self.assertFalse(any(operation in command for command in runner.calls))

    def test_stop_and_remove_verify_labels_before_execution(self):
        runner = RecordingRunner(sequence=[self._inspect(), podman_ok(), self._inspect(), podman_ok()])
        runtime = self._runtime(runner)
        runtime.stop(fake_oci_app())
        runtime.remove(fake_oci_app())
        self.assertEqual(runner.calls[0][1:], ["container", "inspect", "mc-demo"])
        self.assertEqual(runner.calls[1][1], "stop")
        self.assertEqual(runner.calls[1][-1], "mc-demo")
        self.assertEqual(runner.calls[2][1:], ["container", "inspect", "mc-demo"])
        self.assertEqual(runner.calls[3][1], "rm")
        self.assertEqual(runner.calls[3][-1], "mc-demo")

    def test_status_parses_running_health_and_loopback_port(self):
        for health, expected in ((None, None), ("healthy", True), ("unhealthy", False)):
            with self.subTest(health=health):
                state = {"Running": True}
                if health is not None:
                    state["Health"] = {"Status": health}
                status = self._runtime(RecordingRunner(sequence=[self._inspect(state)])).status(
                    fake_oci_app()
                )
                self.assertTrue(status.exists)
                self.assertTrue(status.running)
                self.assertEqual(status.healthy, expected)
                self.assertEqual(status.container_id, "container-id")
                self.assertEqual(status.host_port, 5012)

    def test_status_reports_stopped_container(self):
        status = self._runtime(RecordingRunner(sequence=[self._inspect({"Running": False})])).status(
            fake_oci_app()
        )
        self.assertTrue(status.exists)
        self.assertFalse(status.running)
        self.assertIsNone(status.healthy)

    def test_logs_clamps_tail_limit(self):
        runner = RecordingRunner(stdout="recent logs")
        result = self._runtime(runner).logs(fake_oci_app(), 999999)
        self.assertEqual(result, "recent logs")
        tail_index = runner.calls[-1].index("--tail")
        self.assertEqual(runner.calls[-1][tail_index + 1], "1000")


class LifecycleDB:
    def refresh(self, app):
        pass

    def __init__(self):
        self.commits = 0
        self.rollbacks = 0

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1


class LifecyclePodman:
    def __init__(
        self, *, start_id="cid", status=None, start_error=None, remove_error=None
    ):
        self.start_id = start_id
        self.current_status = status or types.SimpleNamespace(
            exists=True,
            running=True,
            healthy=True,
            container_id=start_id,
            host_port=5012,
        )
        self.start_error = start_error
        self.remove_error = remove_error
        self.calls = []

    def start(self, app, host_port):
        self.calls.append(("start", host_port))
        if self.start_error:
            raise self.start_error
        return self.start_id

    def stop(self, app):
        self.calls.append(("stop", app.container_id))

    def remove(self, app):
        self.calls.append(("remove", app.container_id))
        if self.remove_error:
            raise self.remove_error

    def status(self, app):
        self.calls.append(("status", app.container_id))
        return self.current_status

    def logs(self, app, limit, include_history=False):
        self.calls.append(("logs", limit))
        return "first line\nsecond line\n"


def fake_lifecycle_app(runtime_type="python", **overrides):
    values = {
        "app_id": "demo",
        "runtime_type": runtime_type,
        "image_ref": "localhost/demo:1",
        "container_id": "",
        "container_port": 8080,
        "max_memory_mb": 512,
        "max_cpu": 1.0,
        "status": "stopped",
        "pid": -1,
        "port": 0,
        "updated_at": None,
    }
    values.update(overrides)
    return types.SimpleNamespace(**values)


class TestAppLifecycleDispatch(unittest.TestCase):
    def test_python_start_uses_existing_sandbox(self):
        app = fake_lifecycle_app("python", port=5007)
        with mock.patch(
            "app.services.app_lifecycle.run_app_in_sandbox", return_value=1234
        ):
            result = start_app_runtime(app, LifecycleDB())
        self.assertEqual(result.runtime_id, "1234")
        self.assertEqual(result.pid, 1234)
        self.assertEqual(result.port, 5007)

    def test_oci_start_allocates_port_and_persists_runtime_state(self):
        app = fake_lifecycle_app("oci")
        db = LifecycleDB()
        runtime = LifecyclePodman()
        with mock.patch(
            "app.services.app_lifecycle.allocate_port", return_value=5012
        ):
            result = start_app_runtime(app, db, runtime=runtime)
        self.assertEqual(result.runtime_id, "cid")
        self.assertEqual(result.pid, -1)
        self.assertEqual(result.port, 5012)
        self.assertEqual(app.container_id, "cid")
        self.assertEqual(app.status, "running")
        self.assertEqual(runtime.calls[0], ("start", 5012))
        self.assertGreaterEqual(db.commits, 1)

    def test_unknown_runtime_is_rejected(self):
        db = LifecycleDB()
        with self.assertRaisesRegex(SandboxError, "runtime"):
            start_app_runtime(fake_lifecycle_app("invalid"), db)
        self.assertEqual(db.commits, 0)

    def test_oci_start_failure_marks_error_and_releases_port(self):
        from app.services.container_runtime import ContainerRuntimeError

        app = fake_lifecycle_app("oci")
        db = LifecycleDB()
        runtime = LifecyclePodman(start_error=ContainerRuntimeError("boom"))
        with mock.patch(
            "app.services.app_lifecycle.allocate_port", return_value=5012
        ):
            with self.assertRaisesRegex(SandboxError, "boom"):
                start_app_runtime(app, db, runtime=runtime)
        self.assertEqual(app.status, "error")
        self.assertEqual(app.pid, -1)
        self.assertEqual(app.port, 0)
        self.assertEqual(app.container_id, "")
        self.assertGreaterEqual(db.commits, 1)

    def test_oci_stop_remove_status_and_logs_dispatch(self):
        app = fake_lifecycle_app(
            "oci", container_id="cid", status="running", pid=-1, port=5012
        )
        db = LifecycleDB()
        runtime = LifecyclePodman()

        status_result = get_app_runtime_status(app, runtime=runtime)
        log_result = get_app_runtime_logs(app, 20, runtime=runtime)
        stop_app_runtime(app, db, runtime=runtime)

        self.assertEqual(status_result["status"], "running")
        self.assertEqual(status_result["container_id"], "cid")
        self.assertEqual(status_result["pid"], -1)
        self.assertEqual([item["message"] for item in log_result], [
            "first line", "second line",
        ])
        self.assertEqual(app.status, "stopped")
        self.assertEqual(app.port, 0)
        self.assertEqual(app.container_id, "cid")

        remove_app_runtime(app, db, runtime=runtime)
        self.assertEqual(app.container_id, "")
        self.assertIn(("remove", "cid"), runtime.calls)

    def test_oci_restart_removes_old_container_before_new_start(self):
        app = fake_lifecycle_app(
            "oci", container_id="old-cid", status="running", port=5011
        )
        db = LifecycleDB()
        runtime = LifecyclePodman(start_id="new-cid")
        with mock.patch(
            "app.services.app_lifecycle.allocate_port", return_value=5012
        ):
            result = restart_app_runtime(app, db, runtime=runtime)
        operations = [call[0] for call in runtime.calls]
        self.assertLess(operations.index("stop"), operations.index("remove"))
        self.assertLess(operations.index("remove"), operations.index("start"))
        self.assertEqual(result.runtime_id, "new-cid")

    def test_python_non_start_operations_use_existing_sandbox(self):
        app = fake_lifecycle_app("python", status="running", pid=1234, port=5007)
        db = LifecycleDB()
        sandbox = mock.Mock()
        sandbox.get_status.return_value = {
            "app_id": "demo", "status": "running", "pid": 1234,
        }
        sandbox.get_logs.return_value = [{"message": "python log"}]
        with mock.patch(
            "app.services.app_lifecycle.MicroAppSandbox", return_value=sandbox
        ):
            self.assertEqual(get_app_runtime_status(app, db=db)["pid"], 1234)
            self.assertEqual(get_app_runtime_logs(app, 5, db=db)[0]["message"], "python log")
            stop_app_runtime(app, db)
            remove_app_runtime(app, db)
        sandbox.stop.assert_called_once_with()
        sandbox.cleanup.assert_called_once_with()

    def test_recovery_retains_healthy_running_oci_container(self):
        app = fake_lifecycle_app(
            "oci", container_id="old-cid", status="running", port=5011
        )
        db = LifecycleDB()
        runtime = LifecyclePodman(status=types.SimpleNamespace(
            exists=True,
            running=True,
            healthy=True,
            container_id="actual-cid",
            host_port=5012,
        ))
        result = recover_app_runtime(app, db, runtime=runtime)
        self.assertEqual(result.runtime_id, "actual-cid")
        self.assertEqual(result.port, 5012)
        self.assertEqual(app.container_id, "actual-cid")
        self.assertEqual(app.status, "running")
        self.assertNotIn("start", [call[0] for call in runtime.calls])

    def test_status_marks_unhealthy_oci_error_without_releasing_bound_port(self):
        app = fake_lifecycle_app(
            "oci", container_id="cid", status="running", port=5012
        )
        db = LifecycleDB()
        runtime = LifecyclePodman(status=types.SimpleNamespace(
            exists=True,
            running=True,
            healthy=False,
            container_id="cid",
            host_port=5012,
        ))
        result = get_app_runtime_status(app, runtime=runtime, db=db)
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["port"], 5012)
        self.assertEqual(app.status, "error")
        self.assertEqual(app.port, 5012)

    def test_readiness_cleanup_failure_retains_container_identity_and_port(self):
        from app.services.container_runtime import ContainerRuntimeError

        app = fake_lifecycle_app("oci")
        db = LifecycleDB()
        runtime = LifecyclePodman(
            status=types.SimpleNamespace(
                exists=True,
                running=True,
                healthy=False,
                container_id="cid",
                host_port=5012,
            ),
            remove_error=ContainerRuntimeError("cleanup failed"),
        )
        with mock.patch(
            "app.services.app_lifecycle.allocate_port", return_value=5012
        ):
            with self.assertRaisesRegex(SandboxError, "unhealthy"):
                start_app_runtime(app, db, runtime=runtime)
        self.assertEqual(app.status, "error")
        self.assertEqual(app.container_id, "cid")
        self.assertEqual(app.port, 5012)


class TestAppLifecycleRoutes(unittest.TestCase):
    def test_oci_start_preserves_envelope_without_raw_container_identity(self):
        from app.api import apps as apps_api
        from app.services.app_lifecycle import RuntimeStartResult

        app = fake_lifecycle_app("oci")
        user = types.SimpleNamespace(role="admin", id=1)
        db = LifecycleDB()
        def started(row, session):
            row.status = "running"
            row.port = 5012
            row.container_id = "abcdef0123456789" * 4
            return RuntimeStartResult(row.container_id, -1, 5012)
        with mock.patch.object(apps_api, "_get_app_or_404", return_value=app), mock.patch.object(
            apps_api, "start_app_runtime", side_effect=started,
        ):
            result = apps_api.start_app("demo", db=db, user=user)
        self.assertEqual(result, {
            "message": "应用已启动",
            "app_id": "demo",
            "pid": -1,
            "port": 5012,
            "status": "running",
            "availability": "available",
            "runtime_backend": "podman",
            "runtime_id_summary": "abcdef012345",
            "container_health": "unknown",
        })
        self.assertNotIn("container_id", result)

    def test_oci_scan_is_rejected_before_source_directory_access(self):
        from app.api import apps as apps_api

        app = fake_lifecycle_app("oci")
        user = types.SimpleNamespace(role="admin", id=1)
        with mock.patch.object(apps_api, "_get_app_or_404", return_value=app):
            with self.assertRaises(HTTPException) as caught:
                apps_api.scan_app_code("demo", db=LifecycleDB(), user=user)
        self.assertEqual(caught.exception.status_code, 400)
        self.assertIn("OCI", str(caught.exception.detail))


class TestSandboxHardening(unittest.TestCase):
    def test_seccomp_filter_structure(self):
        prog = build_seccomp_filter(set(SECCOMP_BLOCKED_X86_64))
        self.assertEqual(len(prog) % 8, 0)
        # 第一条：LD W ABS seccomp_data.nr
        self.assertEqual(prog[0:2], struct.pack("<H", 0x20))
        # 每条黑名单 → JEQ + KILL 两条指令
        self.assertEqual(
            len(prog) // 8, 1 + 2 * len(SECCOMP_BLOCKED_X86_64) + 1
        )
        # 最后一条：RET ALLOW
        last = prog[-8:]
        code, jt, jf, k = struct.unpack("<HBB I", last)
        self.assertEqual(code, 0x06)
        self.assertEqual(k, SECCOMP_RET_ALLOW)

    def test_parse_cgroup_path(self):
        self.assertEqual(
            parse_cgroup_path("0::/system.slice/microcapsule.service\n"),
            "/system.slice/microcapsule.service",
        )
        self.assertIsNone(parse_cgroup_path("1::/user.slice/foo"))
        self.assertIsNone(parse_cgroup_path(""))

    def test_build_run_command_plain(self):
        cmd = build_run_command("/venv/bin/python", "/apps/a/main.py", 300, "", "")
        self.assertNotIn("sudo", cmd)
        self.assertIn("/usr/bin/setpriv", cmd)
        self.assertIn("--no-new-privs", cmd)
        self.assertIn("--rlimit=cpu=300:300", cmd)
        self.assertEqual(cmd[-2:], ["/venv/bin/python", "/apps/a/main.py"])

    def test_build_run_command_with_user_and_seccomp(self):
        cmd = build_run_command(
            "/venv/bin/python", "/apps/a/main.py", 300, "/tmp/mc-seccomp-x.bpf", "microapps"
        )
        self.assertTrue(cmd[:2] == ["sudo", "-n"])
        self.assertIn("-u", cmd)
        self.assertIn("microapps", cmd)
        self.assertIn("--seccomp-filter=/tmp/mc-seccomp-x.bpf", cmd)

    def test_build_bwrap_command(self):
        cmd = build_bwrap_command(
            "/opt/microcapsule/apps/a/venv/bin/python",
            "/opt/microcapsule/apps/a/main.py",
            "/opt/microcapsule/apps/a",
            "a",
            300,
        )
        self.assertEqual(cmd[0], "/usr/bin/bwrap")
        self.assertIn("--unshare-user", cmd)
        self.assertIn("--share-net", cmd)
        self.assertIn("--die-with-parent", cmd)
        self.assertFalse(any(arg.startswith("--rlimit") for arg in cmd))
        # 平台根目录被 tmpfs 覆盖、仅本应用目录被绑定暴露
        self.assertIn("--tmpfs", cmd)
        self.assertIn("/opt/microcapsule/apps/a", cmd)
        self.assertIn("/app", cmd)
        self.assertEqual(cmd[-2:], [
            "/opt/microcapsule/apps/a/venv/bin/python",
            "/opt/microcapsule/apps/a/main.py",
        ])


class TestLogRotation(unittest.TestCase):
    def test_daily_handler_size_rotation(self):
        import logging
        from app.log_utils import DailyRotatingFileHandler
        log_dir = tempfile.mkdtemp()
        try:
            handler = DailyRotatingFileHandler(log_dir, "plat", max_bytes=200, backup_days=30)
            lg = logging.getLogger("test.rotation")
            lg.handlers.clear()
            lg.addHandler(handler)
            lg.setLevel(logging.INFO)
            lg.propagate = False
            for i in range(40):
                lg.info("line-%02d %s", i, "x" * 30)
            handler.close()
            files = [f for f in os.listdir(log_dir) if f.endswith(".log")]
            self.assertGreater(len(files), 1)
        finally:
            shutil.rmtree(log_dir, ignore_errors=True)

    def test_sandbox_log_rotation(self):
        from app.services.sandbox import MicroAppSandbox
        app = types.SimpleNamespace(app_id="testlogapp", port=5000)
        sandbox = MicroAppSandbox(app, None)
        try:
            for _ in range(30):
                sandbox._write_log("stdout", "x" * 50)
            sandbox._close_log_file()
            tmp = tempfile.gettempdir()
            files = [
                f for f in os.listdir(tmp)
                if f.startswith("testlogapp.") and f.endswith(".log")
            ]
            self.assertGreater(len(files), 1)
        finally:
            tmp = tempfile.gettempdir()
            for f in os.listdir(tmp):
                if f.startswith("testlogapp.") and f.endswith(".log"):
                    os.remove(os.path.join(tmp, f))


if __name__ == "__main__":
    unittest.main(verbosity=2)
