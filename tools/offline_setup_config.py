"""Validate the root-only configuration passed from the offline setup wizard."""

from __future__ import annotations

import ipaddress
import json
import os
from pathlib import Path
import re
import stat
import sys


FIELDS = (
    "admin_username", "admin_password", "platform_port", "db_remote_enabled",
    "db_client_ip", "db_username", "db_password", "db_mode",
    "external_db_host", "external_db_port", "external_db_name",
    "external_db_username", "external_db_password",
)
USERNAME = re.compile(r"^[A-Za-z0-9_]{3,32}$")


def validate_setup_config(value: object) -> dict:
    if not isinstance(value, dict) or set(value) != set(FIELDS):
        raise ValueError("安装配置字段不完整")
    admin_username = value["admin_username"]
    admin_password = value["admin_password"]
    port = value["platform_port"]
    remote = value["db_remote_enabled"]
    client = value["db_client_ip"]
    db_username = value["db_username"]
    db_password = value["db_password"]
    mode = value["db_mode"]
    if mode not in ("local", "external"):
        raise ValueError("数据库部署方式无效")
    if not isinstance(admin_username, str) or not USERNAME.fullmatch(admin_username):
        raise ValueError("平台管理员账号须为 3–32 位字母、数字或下划线")
    if (not isinstance(admin_password, str) or not 12 <= len(admin_password.encode("utf-8")) <= 72
            or any(ord(c) < 32 or ord(c) == 127 for c in admin_password)):
        raise ValueError("平台管理员密码须为 12–72 字节且不能包含控制字符")
    if type(port) is not int or port < 1024 or port > 65535 or port in (5432, 8081):
        raise ValueError("平台端口须为 1024–65535，且不能与 PostgreSQL 或应用网关冲突")
    if type(remote) is not bool:
        raise ValueError("数据库远程访问选项无效")
    if not isinstance(client, str):
        raise ValueError("数据库客户端 IP 无效")
    if remote:
        try:
            network = ipaddress.ip_network(client, strict=False)
        except ValueError as exc:
            raise ValueError("请输入数据库客户端 IP 或 CIDR 网段") from exc
        if (network.network_address.is_multicast or network.network_address.is_unspecified
                or network.prefixlen < (16 if network.version == 4 else 64)):
            raise ValueError("数据库访问范围过宽；IPv4 最宽 /16，IPv6 最宽 /64")
        client = str(network)
    elif client:
        raise ValueError("关闭远程访问时，数据库客户端 IP 应留空")
    if mode == "external" and remote:
        raise ValueError("外部数据库的远程访问规则须在数据库服务器上配置")
    if (not isinstance(db_username, str) or (mode == "local" and not USERNAME.fullmatch(db_username))
            or (mode == "external" and db_username)
            or db_username.lower() in {"postgres", "micro", "admin"}):
        raise ValueError("数据库账号须为 3–32 位字母、数字或下划线，且不能使用保留账号")
    if (not isinstance(db_password, str) or len(db_password.encode("utf-8")) > 128
            or (db_password and len(db_password.encode("utf-8")) < 16)
            or any(ord(c) < 32 or ord(c) == 127 for c in db_password)):
        raise ValueError("数据库密码留空可自动生成；自定义密码须为 16–128 字节且不能包含控制字符")
    external = {key: value[key] for key in FIELDS if key.startswith("external_db_")}
    if mode == "external":
        if db_username or db_password:
            raise ValueError("外部数据库不使用本机管理账号")
        try:
            host = ipaddress.ip_address(external["external_db_host"])
        except (ValueError, TypeError) as exc:
            raise ValueError("外部数据库地址须为有效 IP") from exc
        if host.is_unspecified or host.is_multicast or host.is_loopback or host.is_link_local:
            raise ValueError("外部数据库地址须为非本机的可连接 IP")
        external["external_db_host"] = str(host)
        db_port = external["external_db_port"]
        if type(db_port) is not int or not 1 <= db_port <= 65535:
            raise ValueError("外部数据库端口无效")
        for key in ("external_db_name", "external_db_username"):
            if not isinstance(external[key], str) or not USERNAME.fullmatch(external[key]):
                raise ValueError("外部数据库名和账号须为 3–32 位字母、数字或下划线")
        secret = external["external_db_password"]
        if not isinstance(secret, str) or not 1 <= len(secret.encode("utf-8")) <= 128 or any(ord(c) < 32 or ord(c) == 127 for c in secret):
            raise ValueError("外部数据库密码不能为空，且不能包含控制字符")
    elif external != {"external_db_host": "", "external_db_port": 5432,
                      "external_db_name": "", "external_db_username": "",
                      "external_db_password": ""}:
        raise ValueError("使用本机数据库时，外部数据库字段应留空")
    return {
        "admin_username": admin_username, "admin_password": admin_password,
        "platform_port": port, "db_remote_enabled": remote,
        "db_client_ip": client, "db_username": db_username,
        "db_password": db_password,
        "db_mode": mode, **external,
    }


def read_setup_file(path: Path) -> dict:
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o077:
            raise ValueError("安装配置文件必须由 root 独占")
        raw = stream.read(8193)
    if len(raw) > 8192:
        raise ValueError("安装配置文件过大")
    return validate_setup_config(json.loads(raw))


def main() -> None:
    if len(sys.argv) < 3:
        raise SystemExit("Usage: offline_setup_config.py emit|admin-file CONFIG [OUTPUT UID GID]")
    action, path = sys.argv[1:3]
    config = read_setup_file(Path(path))
    if action == "emit" and len(sys.argv) == 3:
        values = [
            config["admin_username"], config["admin_password"],
            str(config["platform_port"]), "1" if config["db_remote_enabled"] else "0",
            config["db_client_ip"], config["db_username"], config["db_password"],
            config["db_mode"], config["external_db_host"], str(config["external_db_port"]),
            config["external_db_name"], config["external_db_username"], config["external_db_password"],
        ]
        sys.stdout.buffer.write(("\0".join(values) + "\0").encode("utf-8"))
    elif action == "admin-file" and len(sys.argv) == 6:
        target = Path(sys.argv[3])
        payload = json.dumps({
            "username": config["admin_username"],
            "password": config["admin_password"],
        }, ensure_ascii=False).encode("utf-8")
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
        with os.fdopen(fd, "wb") as output:
            os.fchmod(output.fileno(), 0o600)
            os.fchown(output.fileno(), int(sys.argv[4]), int(sys.argv[5]))
            output.write(payload)
    else:
        raise SystemExit("Invalid setup configuration action")


if __name__ == "__main__":
    main()
