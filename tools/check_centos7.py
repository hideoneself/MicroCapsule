#!/usr/bin/env python3
"""
MicroCapsule — CentOS 7 兼容性诊断脚本

检查系统环境、关键模块导入、目录权限等，输出诊断结果。
"""
import os
import sys
import platform
import ctypes
import subprocess
import tempfile
import importlib


def log_pass(msg):
    print(f"  [PASS] {msg}")


def log_warn(msg):
    print(f"  [WARN] {msg}")


def log_fail(msg):
    print(f"  [FAIL] {msg}")


def check_glibc():
    """检查 glibc 版本"""
    try:
        libc = ctypes.CDLL("libc.so.6")
        # gnu_get_libc_version() returns a char*
        func = libc.gnu_get_libc_version
        func.restype = ctypes.c_char_p
        version = func().decode()
        ver_parts = version.split(".")
        major = int(ver_parts[0])
        minor = int(ver_parts[1].split("-")[0]) if len(ver_parts) > 1 else 0

        print(f"\n[系统] glibc 版本: {version}")
        if (major, minor) < (2, 17):
            log_fail(f"glibc {version} < 2.17，此系统不受支持")
            return False
        elif (major, minor) < (2, 28):
            log_warn(f"glibc {version} < 2.28，manylinux_2_28 的 wheel 不可用")
        else:
            log_pass(f"glibc {version} >= 2.28，所有 wheel 可用")
        return True
    except Exception as e:
        log_fail(f"检查 glibc 失败: {e}")
        return False


def check_python():
    """检查 Python 版本和环境"""
    print(f"\n[系统] Python: {sys.version}")
    print(f"  path: {sys.executable}")

    if sys.version_info < (3, 10):
        log_fail(f"Python {sys.version_info.major}.{sys.version_info.minor} < 3.10")
        return False
    else:
        log_pass(f"Python >= 3.10")
        return True


def check_module(name, display_name=None):
    """尝试导入一个模块"""
    try:
        importlib.import_module(name)
        mod = sys.modules[name]
        ver = getattr(mod, "__version__", getattr(mod, "VERSION", "?"))
        log_pass(f"{display_name or name} ({ver})")
        return True
    except ImportError as e:
        log_fail(f"{display_name or name} 导入失败: {e}")
        return False
    except Exception as e:
        log_fail(f"{display_name or name} 加载失败: {e}")
        return False


def check_crypto():
    """单独检查 cryptography / bcrypt 等库，它们容易有 C 扩展兼容性问题"""
    checks = [
        ("cffi", "cffi"),
        ("cryptography", "cryptography"),
        ("bcrypt", "bcrypt"),
        ("jose", "python-jose"),
    ]
    all_ok = True
    for mod_name, display in checks:
        try:
            importlib.import_module(mod_name)
            log_pass(f"{display} OK")
        except Exception as e:
            log_fail(f"{display} 加载失败: {e}")
            all_ok = False

    # 额外: 实际测试 bcrypt 哈希
    try:
        import bcrypt
        h = bcrypt.hashpw(b"test", bcrypt.gensalt(rounds=4))
        assert bcrypt.checkpw(b"test", h)
        log_pass("bcrypt hash/verify 功能正常")
    except Exception as e:
        log_fail(f"bcrypt hash/verify 测试失败: {e}")
        all_ok = False

    # 额外: 实际测试 JWT encode/decode
    try:
        from jose import jwt
        token = jwt.encode({"sub": "1", "test": True}, "test-key", algorithm="HS256")
        payload = jwt.decode(token, "test-key", algorithms=["HS256"])
        assert payload.get("test") is True
        log_pass("JWT encode/decode 功能正常")
    except Exception as e:
        log_fail(f"JWT encode/decode 测试失败: {e}")
        all_ok = False

    # 额外: 实际测试 cryptography
    try:
        from cryptography.fernet import Fernet
        key = Fernet.generate_key()
        f = Fernet(key)
        ct = f.encrypt(b"test")
        assert f.decrypt(ct) == b"test"
        log_pass("cryptography Fernet encrypt/decrypt 功能正常")
    except Exception as e:
        log_fail(f"cryptography Fernet 测试失败: {e}")
        all_ok = False

    return all_ok


def check_project_structure():
    """检查项目文件结构"""
    print(f"\n[项目结构]")
    base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    checks = {
        "config.ini": os.path.join(base, "config.ini"),
        "app/main.py": os.path.join(base, "app", "main.py"),
        "app/models/user.py": os.path.join(base, "app", "models", "user.py"),
        "app/services/auth.py": os.path.join(base, "app", "services", "auth.py"),
    }
    all_ok = True
    for name, path in checks.items():
        if os.path.exists(path):
            log_pass(f"{name} 存在")
        else:
            log_fail(f"{name} 不存在")
            all_ok = False

    # 检查目录权限
    dirs = ["data", "logs", "uploads", "apps"]
    for d in dirs:
        path = os.path.join(base, d)
        if os.path.isdir(path):
            if os.access(path, os.W_OK):
                log_pass(f"目录 {d}/ 存在且可写")
            else:
                log_fail(f"目录 {d}/ 不可写")
                all_ok = False
        else:
            log_warn(f"目录 {d}/ 不存在（首次启动会自动创建）")

    return all_ok


def main():
    print("=" * 60)
    print("  微舱 MicroCapsule — CentOS 7 兼容性诊断")
    print("=" * 60)

    results = []

    print("\n--- 1. 系统环境 ---")
    results.append(("glibc", check_glibc()))
    results.append(("python", check_python()))

    print("\n--- 2. Web 框架依赖 ---")
    results.append(("fastapi", check_module("fastapi", "FastAPI")))
    results.append(("uvicorn", check_module("uvicorn", "uvicorn")))
    results.append(("sqlalchemy", check_module("sqlalchemy", "SQLAlchemy")))

    print("\n--- 3. 加密/认证依赖 ---")
    crypto_ok = check_crypto()
    results.append(("crypto/jwt", crypto_ok))

    print("\n--- 4. 项目结构 ---")
    project_ok = check_project_structure()
    results.append(("project", project_ok))

    # 汇总
    print("\n" + "=" * 60)
    total = len(results)
    passed = sum(1 for _, ok in results if ok)
    failed = total - passed
    print(f"  结果: {passed}/{total} 项通过, {failed} 项失败")
    if failed == 0:
        print("  系统核心功能应正常工作。")
    else:
        print("  存在兼容性问题，请参考上方 FAIL 条目排查。")
    print("=" * 60)

    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
