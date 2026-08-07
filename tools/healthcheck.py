#!/usr/bin/env python3
"""
微舱平台启动健康检查（供 systemd ExecStartPost 使用）

轮询 /healthz 直到返回 200，或超过等待时间后以非零退出
（systemd 会据此将启动失败的单元标记为 failed，供重启/告警判断）。
"""
import sys
import time
import urllib.request
import configparser
from pathlib import Path

MAX_WAIT_SECONDS = 30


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
    url = f"http://127.0.0.1:{port}/healthz"
    deadline = time.time() + MAX_WAIT_SECONDS
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=2) as resp:
                if resp.status == 200:
                    print(f"健康检查通过: /healthz OK (port={port})")
                    return 0
        except Exception:
            pass
        time.sleep(1)
    print(
        f"健康检查失败: {MAX_WAIT_SECONDS} 秒内 /healthz (port={port}) 未就绪",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    sys.exit(main())
