#!/usr/bin/env python3
"""
微舱平台启动健康检查（供 systemd ExecStartPost 使用）

轮询 /healthz 直到返回 200，或超过等待时间后以非零退出
（systemd 会据此将启动失败的单元标记为 failed，供重启/告警判断）。
"""
import sys
import time
import urllib.request

PORT = 8080
MAX_WAIT_SECONDS = 30
URL = f"http://127.0.0.1:{PORT}/healthz"


def main() -> int:
    deadline = time.time() + MAX_WAIT_SECONDS
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(URL, timeout=2) as resp:
                if resp.status == 200:
                    print("健康检查通过: /healthz OK")
                    return 0
        except Exception:
            pass
        time.sleep(1)
    print(f"健康检查失败: {MAX_WAIT_SECONDS} 秒内 /healthz 未就绪", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
