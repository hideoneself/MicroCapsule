#!/usr/bin/env python3
"""
微舱平台启动健康检查（供 systemd ExecStartPost 使用）

轮询 /healthz 直到返回 200，或超过等待时间后以非零退出
（systemd 会据此将启动失败的单元标记为 failed，供重启/告警判断）。
"""
import sys
import time
import json
import urllib.request
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlsplit
import configparser
from pathlib import Path

MAX_WAIT_SECONDS = 150


class _AssetParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.urls = []

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "script" and values.get("src"):
            self.urls.append(values["src"])
        elif tag == "link" and values.get("href"):
            self.urls.append(values["href"])


def verify_asset_versions(index_html: str, metadata: dict) -> None:
    """Require the index JS/CSS query tokens to match the public version API."""
    asset_version = metadata.get("asset_version") if isinstance(metadata, dict) else None
    if not isinstance(asset_version, str) or not asset_version:
        raise ValueError("静态资源版本 API 未返回有效版本")

    parser = _AssetParser()
    parser.feed(index_html)
    expected_paths = {"static/js/app.js", "static/css/style.css"}
    observed = {path: [] for path in expected_paths}
    for url in parser.urls:
        if (
            url.startswith("//")
            or "\\" in url
            or any(ord(character) <= 0x20 or ord(character) == 0x7F for character in url)
        ):
            raise ValueError("首页静态资源版本引用格式不安全")
        parsed = urlsplit(url)
        if parsed.path.startswith("/"):
            path = parsed.path[1:]
            is_allowed_path = parsed.path == "/" + path and path in expected_paths
        else:
            path = parsed.path
            is_allowed_path = path in expected_paths
        if is_allowed_path:
            if parsed.scheme or parsed.netloc:
                raise ValueError("首页静态资源版本引用了外部地址")
            observed[path].append(
                parse_qs(parsed.query, keep_blank_values=True).get("v", [])
            )
    if any(
        references != [[asset_version]] for references in observed.values()
    ):
        raise ValueError("首页静态资源版本与版本 API 不一致")


def verify_platform(base_url: str) -> None:
    """Verify health, index HTML, and the installed static asset version together."""
    with urllib.request.urlopen(f"{base_url}/healthz", timeout=2) as response:
        if response.status != 200:
            raise ValueError("/healthz 未返回 200")
    with urllib.request.urlopen(f"{base_url}/", timeout=2) as response:
        if response.status != 200:
            raise ValueError("首页未返回 200")
        index_html = response.read().decode("utf-8")
    with urllib.request.urlopen(f"{base_url}/api/system/version", timeout=2) as response:
        if response.status != 200:
            raise ValueError("版本 API 未返回 200")
        metadata = json.loads(response.read().decode("utf-8"))
    verify_asset_versions(index_html, metadata)


def detect_port() -> int:
    """从 config.ini 读取 server.port（与平台实际监听端口保持一致），失败回退 8080"""
    try:
        cfg_path = Path(__file__).resolve().parent.parent / "config.ini"
        cfg = configparser.ConfigParser()
        cfg.read(cfg_path, encoding="utf-8")
        return cfg.getint("server", "port", fallback=8080)
    except Exception:
        return 8080


def main() -> int:
    port = detect_port()
    base_url = f"http://127.0.0.1:{port}"
    deadline = time.time() + MAX_WAIT_SECONDS
    while time.time() < deadline:
        try:
            verify_platform(base_url)
            print(f"健康检查通过: 平台、版本 API 和静态资源一致 (port={port})")
            return 0
        except Exception:
            pass
        time.sleep(1)
    print(
        f"健康检查失败: {MAX_WAIT_SECONDS} 秒内平台或静态资源版本校验未通过 (port={port})",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    sys.exit(main())
