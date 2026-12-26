#!/usr/bin/env python3
"""One-time LAN web wizard for the signed Ubuntu 24.04 offline installer."""

from __future__ import annotations

import argparse
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
import os
from pathlib import Path
import platform
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading

_tools = Path(__file__).resolve().parent / "backend" / "tools"
if not _tools.is_dir():
    _tools = Path(__file__).resolve().parent / "tools"
sys.path.insert(0, str(_tools))
from offline_setup_config import validate_setup_config  # noqa: E402


PAGE = """<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="referrer" content="no-referrer"><title>微舱离线安装</title><style>
:root{font-family:system-ui,-apple-system,"PingFang SC",sans-serif;color:#e7edf8;background:#101724}*{box-sizing:border-box}body{margin:0;background:radial-gradient(circle at 15% 0%,#203756 0,#101724 45%);min-height:100vh}.wrap{max-width:960px;margin:auto;padding:36px 20px 80px}.eyebrow{color:#7db5ff;font-size:13px;letter-spacing:.16em}h1{margin:10px 0;font-size:32px}p{color:#a8b8ce;line-height:1.6}.grid{display:grid;grid-template-columns:1fr 1fr;gap:18px}.card{background:#182335;border:1px solid #33445e;border-radius:18px;padding:23px;margin-top:19px;box-shadow:0 12px 38px #050a1555}h2{font-size:18px;margin:0 0 18px}.field{margin:13px 0}label{display:block;font-size:13px;color:#bfd0e7;margin-bottom:7px}input{width:100%;border:1px solid #435772;border-radius:10px;background:#0e1827;color:#fff;padding:12px 13px;font:inherit;outline:none}input:focus{border-color:#77afff;box-shadow:0 0 0 3px #477ecb33}.hint{font-size:12px;margin-top:6px}.toggle{display:flex;gap:10px;align-items:center;color:#d9e5f5}.toggle input{width:auto;accent-color:#6aa8ff}.actions{display:flex;gap:14px;align-items:center;margin-top:22px}button{border:0;border-radius:10px;background:#69a6ff;color:#07172b;padding:13px 20px;font-weight:700;cursor:pointer}button:disabled{opacity:.45;cursor:not-allowed}.badge{color:#83cbad;background:#123b35;border-radius:99px;padding:5px 11px;font-size:12px}pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#0b1421;color:#b8d0ec;border-radius:11px;padding:16px;max-height:310px;overflow:auto;font-size:12px}.error{color:#ffaeae}.ok{color:#92d9b8}@media(max-width:700px){.grid{grid-template-columns:1fr}h1{font-size:26px}}
select{width:100%;border:1px solid #435772;border-radius:10px;background:#0e1827;color:#fff;padding:12px 13px;font:inherit}#local_db[hidden],#external_db[hidden],#client_wrap[hidden]{display:none}
</style></head><body><div class="wrap"><div class="eyebrow">MICROCAPSULE · OFFLINE SETUP</div><h1>微舱离线安装</h1><p>在隔离的可信局域网内，直接访问服务器 IP 和随机端口。HTTP 会明文传输填写的密码；请勿将安装向导端口开放到互联网。提交后，安装器会完成签名验证、数据库初始化与服务启动。</p>
<form id="setup"><div class="grid"><section class="card"><h2>01 · 平台配置</h2><div class="field"><label>一次性安装码</label><input id="token" type="password" autocomplete="off" required><div class="hint">在启动向导的终端中查看</div></div><div class="field"><label>管理员账号</label><input id="admin_username" placeholder="自行输入管理员账号" pattern="[A-Za-z0-9_]{3,32}" required></div><div class="field"><label>管理员密码</label><input id="admin_password" type="password" autocomplete="new-password" minlength="12" required></div><div class="field"><label>确认管理员密码</label><input id="admin_confirm" type="password" autocomplete="new-password" required></div><div class="field"><label>平台端口</label><input id="platform_port" type="number" value="__SUGGESTED_PORT__" min="1024" max="65535" required><div class="hint">已随机选择一个可用端口，也可以自行修改</div></div></section>
<section class="card"><h2>02 · PostgreSQL 19</h2><div class="field"><label>数据库位置</label><select id="db_mode"><option value="local">安装在本机</option><option value="external">连接现有外部数据库</option></select></div><div id="local_db"><div class="field"><label>数据库管理账号</label><input id="db_username" placeholder="自行输入数据库管理账号" pattern="[A-Za-z0-9_]{3,32}" required></div><div class="field"><label>数据库管理密码</label><input id="db_password" type="password" autocomplete="new-password" placeholder="留空则自动生成随机密码"><div class="hint">自定义密码至少 16 字节；留空后凭据会保存到服务器 root 文件</div></div><div class="field"><label class="toggle"><input id="db_remote_enabled" type="checkbox">允许从指定电脑或网段远程连接本机数据库</label></div><div class="field" id="client_wrap" hidden><label>允许连接的客户端 IP 或 CIDR 网段</label><input id="db_client_ip" placeholder="输入实际客户端 IP 或网段"><div class="hint">单个 IP 自动限制为 /32 或 /128；网段范围 IPv4 最宽 /16、IPv6 最宽 /64，连接须使用 SSL</div></div></div><div id="external_db" hidden><p>需提前在 PostgreSQL 19 服务器创建空数据库及普通账号，允许安装机 IP 连接。安装器会检查 TLS、版本和空库，再创建平台表。</p><div class="field"><label>数据库服务器 IP</label><input id="external_db_host" placeholder="例如 10.10.10.230"></div><div class="field"><label>数据库端口</label><input id="external_db_port" type="number" value="5432" min="1" max="65535"></div><div class="field"><label>数据库名</label><input id="external_db_name" placeholder="microcapsule" pattern="[A-Za-z0-9_]{3,32}"></div><div class="field"><label>数据库账号</label><input id="external_db_username" pattern="[A-Za-z0-9_]{3,32}"></div><div class="field"><label>数据库密码</label><input id="external_db_password" type="password" autocomplete="new-password"></div></div></section></div>
<div class="card"><h2>03 · 确认并安装</h2><p>安装前请创建虚拟机快照。此向导仅用于全新 Ubuntu 24.04 系统，安装开始后不可在本页面重复执行。</p><div class="actions"><button id="start" type="submit">检查并开始安装</button><span class="badge" id="state">等待配置</span></div><p id="message" role="status"></p><pre id="log" hidden></pre></div></form></div>
<script>
const $=id=>document.getElementById(id), form=$('setup');let token='';let timer=null;
$('db_remote_enabled').onchange=()=>{$('client_wrap').hidden=!$('db_remote_enabled').checked;$('db_client_ip').required=$('db_remote_enabled').checked;if(!$('db_remote_enabled').checked)$('db_client_ip').value=''};
$('db_mode').onchange=()=>{const external=$('db_mode').value==='external';$('local_db').hidden=external;$('external_db').hidden=!external;$('db_username').required=!external;for(const id of ['external_db_host','external_db_name','external_db_username','external_db_password'])$(id).required=external;if(external){$('db_remote_enabled').checked=false;$('db_remote_enabled').onchange();$('db_username').value='';$('db_password').value=''}else{for(const id of ['external_db_host','external_db_name','external_db_username','external_db_password'])$(id).value='';$('external_db_port').value='5432'}};
async function poll(){try{const r=await fetch('/api/status',{headers:{'X-Setup-Token':token},cache:'no-store'});const x=await r.json();if(!r.ok)throw Error(x.error||'状态读取失败');$('state').textContent=x.phase==='running'?'安装中':x.phase==='succeeded'?'安装完成':'安装失败';$('message').textContent=x.message||'';$('message').className=x.phase==='failed'?'error':'ok';$('log').hidden=false;$('log').textContent=(x.lines||[]).join('\\n');if(x.phase!=='running')clearInterval(timer)}catch(e){$('message').textContent=e.message;clearInterval(timer)}}
form.onsubmit=async e=>{e.preventDefault();if($('admin_password').value!==$('admin_confirm').value){$('message').textContent='两次管理员密码不一致';$('message').className='error';return}token=$('token').value;const data={admin_username:$('admin_username').value,admin_password:$('admin_password').value,platform_port:Number($('platform_port').value),db_remote_enabled:$('db_remote_enabled').checked,db_client_ip:$('db_client_ip').value,db_username:$('db_username').value,db_password:$('db_password').value,db_mode:$('db_mode').value,external_db_host:$('external_db_host').value,external_db_port:Number($('external_db_port').value),external_db_name:$('external_db_name').value,external_db_username:$('external_db_username').value,external_db_password:$('external_db_password').value};try{const r=await fetch('/api/install',{method:'POST',headers:{'Content-Type':'application/json','X-Setup-Token':token},body:JSON.stringify(data)});const x=await r.json();if(!r.ok)throw Error(x.error||'安装请求失败');$('start').disabled=true;for(const input of form.querySelectorAll('input,select'))input.disabled=true;$('state').textContent='安装中';$('message').textContent='正在执行离线安装';await poll();timer=setInterval(poll,2000)}catch(e){$('message').textContent=e.message;$('message').className='error'}};
</script></body></html>"""


def choose_platform_port(*, excluded: tuple[int, ...] = ()) -> int:
    """Suggest an available high port without depending on an internet service."""
    for _ in range(100):
        port = 20000 + secrets.randbelow(40000)
        if port in excluded:
            continue
        try:
            with socket.socket() as probe:
                probe.bind(("0.0.0.0", port))
            return port
        except OSError:
            continue
    raise RuntimeError("无法找到可用的平台端口")


def detect_lan_ip(requested: str | None = None) -> str:
    result = subprocess.run(["ip", "-j", "-4", "address", "show", "scope", "global"],
                            capture_output=True, text=True, timeout=10, check=True)
    addresses = [entry["local"] for interface in json.loads(result.stdout)
                 if interface.get("ifname") != "lo" and interface.get("operstate") == "UP"
                 for entry in interface.get("addr_info", []) if entry.get("family") == "inet"]
    if requested is not None:
        try:
            address = str(ipaddress.IPv4Address(requested))
        except ipaddress.AddressValueError as exc:
            raise SystemExit("--listen-ip 必须是服务器网卡上的 IPv4 地址") from exc
        if address not in addresses:
            raise SystemExit("--listen-ip 不属于已启用的服务器网卡")
        if not ipaddress.IPv4Address(address).is_private:
            raise SystemExit("HTTP 安装向导仅允许绑定私有局域网地址")
        return address
    addresses = [address for address in addresses if ipaddress.IPv4Address(address).is_private]
    if len(addresses) != 1:
        raise SystemExit("无法唯一确定服务器 IP；请用 --listen-ip 指定已启用网卡的 IPv4 地址")
    return addresses[0]


def choose_wizard_port(address: str) -> int:
    for _ in range(100):
        port = 20000 + secrets.randbelow(40000)
        try:
            with socket.socket() as probe:
                probe.bind((address, port))
            return port
        except OSError:
            continue
    raise RuntimeError("无法找到可用的向导端口")


class State:
    def __init__(self, token: str, root: Path, key: Path, suggested_port: int | None = None):
        self.token = token
        self.root = root
        self.key = key
        self.suggested_port = suggested_port or choose_platform_port()
        self.lock = threading.Lock()
        self.phase = "idle"
        self.message = ""
        self.lines: list[str] = []
        self.shutdown_callback = None

    def snapshot(self) -> dict:
        with self.lock:
            return {"phase": self.phase, "message": self.message, "lines": self.lines[-150:]}

    def start(self, config: dict) -> bool:
        with self.lock:
            if self.phase != "idle":
                return False
            self.phase = "running"
            self.message = "正在验证并安装"
        threading.Thread(target=self._install, args=(config,), daemon=True).start()
        return True

    def _install(self, config: dict) -> None:
        try:
            with tempfile.TemporaryDirectory(prefix="microcapsule-setup-") as directory:
                config_file = Path(directory) / "setup.json"
                fd = os.open(config_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as output:
                    json.dump(config, output, ensure_ascii=False)
                command = ["bash", str(self.root / "backend/install.sh"),
                           "--package", str(self.root / "platform_dist.tar.gz"),
                           "--trust-key-id", "prod-1", "--trust-key", str(self.key),
                           "--setup-config", str(config_file)]
                with subprocess.Popen(command, cwd=self.root, stdout=subprocess.PIPE,
                                      stderr=subprocess.STDOUT, text=True, bufsize=1) as process:
                    assert process.stdout is not None
                    for line in process.stdout:
                        # The installer must not print credentials; mask supplied values defensively.
                        for secret in (config["admin_password"], config["db_password"], config["external_db_password"]):
                            if secret:
                                line = line.replace(secret, "[REDACTED]")
                        with self.lock:
                            self.lines.append(line.rstrip()[:1000])
                            self.lines = self.lines[-150:]
                    result = process.wait()
            with self.lock:
                self.phase = "succeeded" if result == 0 else "failed"
                self.message = (f"安装完成：打开 http://服务器IP:{config['platform_port']}/；向导将在两分钟后关闭"
                                if result == 0 else "安装失败；查看记录并恢复安装前快照后重试；向导将在两分钟后关闭")
        except Exception as exc:
            with self.lock:
                self.phase = "failed"
                self.message = f"安装进程异常：{type(exc).__name__}"
        finally:
            if self.shutdown_callback:
                timer = threading.Timer(120, self.shutdown_callback)
                timer.daemon = True
                timer.start()


def make_handler(state: State):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, _format, *_args):
            return  # Never log submitted form data or setup tokens.

        def send_json(self, status: int, body: dict) -> None:
            raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(raw)

        def authorized(self) -> bool:
            return hmac.compare_digest(self.headers.get("X-Setup-Token", ""), state.token)

        def do_GET(self):
            if self.path.partition("?")[0] == "/":
                raw = PAGE.replace("__SUGGESTED_PORT__", str(state.suggested_port)).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Frame-Options", "DENY")
                self.send_header("Referrer-Policy", "no-referrer")
                self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'self'; form-action 'self'")
                self.end_headers()
                self.wfile.write(raw)
            elif self.path == "/api/status" and self.authorized():
                self.send_json(200, state.snapshot())
            else:
                self.send_json(404, {"error": "页面不存在"})

        def do_POST(self):
            if self.path != "/api/install" or not self.authorized():
                self.send_json(403, {"error": "安装码无效"})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 8192 or self.headers.get("Content-Type", "").split(";")[0] != "application/json":
                    raise ValueError("请求格式无效")
                config = validate_setup_config(json.loads(self.rfile.read(length)))
                if Path("/opt/microcapsule").exists() or Path("/etc/postgresql/19/main").exists():
                    raise ValueError("检测到现有平台或 PostgreSQL 集群；此向导仅用于全新安装")
                if config["platform_port"] == self.server.server_port:
                    raise ValueError("平台端口不能与安装向导端口相同")
                with socket.socket() as probe:
                    probe.bind(("0.0.0.0", config["platform_port"]))
            except (ValueError, OSError, json.JSONDecodeError) as exc:
                self.send_json(400, {"error": str(exc)})
                return
            if not state.start(config):
                self.send_json(409, {"error": "安装已开始，不能重复提交"})
                return
            self.send_json(202, {"status": "started"})

    return Handler


def preflight(root: Path, key: Path) -> None:
    if os.geteuid() != 0:
        raise SystemExit("请使用 sudo 启动离线安装向导")
    release = Path("/etc/os-release").read_text()
    if 'ID=ubuntu' not in release or 'VERSION_ID="24.04"' not in release and 'VERSION_ID=24.04' not in release:
        raise SystemExit("仅支持 Ubuntu 24.04")
    if sys.version_info[:2] != (3, 12) or platform.machine() != "x86_64":
        raise SystemExit("需要 Ubuntu 24.04 amd64 的 Python 3.12")
    if Path("/opt/microcapsule").exists() or Path("/etc/postgresql/19/main").exists():
        raise SystemExit("检测到已有安装；请使用平台升级功能")
    if shutil.disk_usage("/").free < 2 * 1024**3:
        raise SystemExit("根分区至少需要 2 GB 可用空间")
    result = subprocess.run(["bash", str(root / "backend/install.sh"),
                             "--check-package", str(root / "platform_dist.tar.gz"),
                             "--trust-key-id", "prod-1", "--trust-key", str(key)],
                            cwd=root, capture_output=True, text=True, timeout=120)
    if result.returncode:
        raise SystemExit("安装包签名或文件清单校验失败：" + result.stderr[-300:])


def main() -> None:
    parser = argparse.ArgumentParser(description="微舱一次性离线 Web 安装向导")
    parser.add_argument("--listen-ip", help="服务器局域网 IPv4 地址；单网卡时自动识别")
    parser.add_argument("--port", type=int, help="HTTP 向导端口；默认随机选择可用端口")
    parser.add_argument("--trust-key", type=Path, default=Path(__file__).resolve().parent.parent / "prod-1.pub")
    args = parser.parse_args()
    if args.port is not None and not 1024 <= args.port <= 65535:
        parser.error("向导端口必须为 1024–65535")
    root = Path(__file__).resolve().parent
    key = args.trust_key.resolve()
    preflight(root, key)
    address = detect_lan_ip(args.listen_ip)
    wizard_port = args.port or choose_wizard_port(address)
    token = secrets.token_urlsafe(24)
    state = State(token, root, key, suggested_port=choose_platform_port(excluded=(wizard_port,)))
    server = ThreadingHTTPServer((address, wizard_port), make_handler(state))
    server.daemon_threads = True
    state.shutdown_callback = server.shutdown
    print(f"向导地址：http://{address}:{wizard_port}/", flush=True)
    print(f"一次性安装码：{token}", flush=True)
    print("HTTP 会明文传输安装密码；仅在隔离的可信局域网使用，安装完成后关闭向导。", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
