"""
核心修复逻辑的聚焦测试（纯标准库实现，通过模块桩绕开 FastAPI/SQLAlchemy 依赖）。

运行: python3 tests/test_fixes.py
"""
import io
import base64
import datetime
import hashlib
import hmac
import json
import os
import shutil
import struct
import sys
import tempfile
import time
import types
import unittest
import zipfile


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
    sqlalchemy = types.ModuleType("sqlalchemy")
    sqlalchemy.orm = orm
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
        default_max_memory_mb=2048,
        default_max_cpu_time_s=300,
        static_scan_enabled=True,
        secret_key="test-secret",
        log_max_bytes=100,
        log_backup_days=30,
    )
    _install_stub("app.config", app_config)

    app_database = types.ModuleType("app.database")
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
        from app.api.admin import _parse_proc_statm
        # 格式: size resident shared text lib data dt  (单位: 页)
        self.assertEqual(
            _parse_proc_statm("100 200 300 400 500 600 700"),
            200 * os.sysconf("SC_PAGE_SIZE") // 1024,
        )
        self.assertEqual(_parse_proc_statm("garbage"), 0)
        self.assertEqual(_parse_proc_statm(""), 0)
        self.assertEqual(_parse_proc_statm("100"), 0)  # 字段不足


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
        self.assertIn("--unshare-all", cmd)
        self.assertIn("--share-net", cmd)
        self.assertIn("--die-with-parent", cmd)
        self.assertIn("--rlimit=cpu=300:300", cmd)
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
