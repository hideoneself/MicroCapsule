"""Critical setup validation and one-time wizard request checks."""

import json
import io
from pathlib import Path
import sys
import threading
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from offline_setup_config import read_setup_file, validate_setup_config

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import offline_setup as wizard
from offline_setup import State, ThreadingHTTPServer, choose_platform_port, make_handler


def valid_config():
    return {
        "admin_username": "platform_admin", "admin_password": "long-admin-password-123",
        "platform_port": 8080, "db_remote_enabled": True,
        "db_client_ip": "10.10.10.0/24", "db_username": "db_manager",
        "db_password": "long-database-password-123",
        "db_mode": "local", "external_db_host": "", "external_db_port": 5432,
        "external_db_name": "", "external_db_username": "", "external_db_password": "",
    }


def test_setup_validation_rejects_unsafe_values():
    assert validate_setup_config(valid_config())["db_client_ip"] == "10.10.10.0/24"
    single = valid_config()
    single["db_client_ip"] = "10.10.10.12"
    assert validate_setup_config(single)["db_client_ip"] == "10.10.10.12/32"
    for field, value in (
        ("platform_port", 8081), ("platform_port", True),
        ("db_client_ip", "0.0.0.0/0"), ("db_client_ip", "10.0.0.0/8"),
        ("db_client_ip", "not-an-address"),
        ("admin_password", "short"), ("db_username", "postgres"),
        ("db_password", "weak"),
    ):
        candidate = valid_config()
        candidate[field] = value
        try:
            validate_setup_config(candidate)
        except ValueError:
            pass
        else:
            raise AssertionError(f"accepted invalid {field}")


def test_external_database_validation():
    external = valid_config()
    external.update(db_mode="external", db_remote_enabled=False, db_client_ip="",
                    db_username="", db_password="", external_db_host="10.10.10.230",
                    external_db_name="microcapsule", external_db_username="micro_app",
                    external_db_password="external-secret")
    assert validate_setup_config(external)["external_db_host"] == "10.10.10.230"
    for changes in (
        {"external_db_host": "localhost"}, {"external_db_host": "127.0.0.1"},
        {"external_db_port": 0}, {"external_db_password": ""},
        {"db_remote_enabled": True, "db_client_ip": "10.10.10.12"},
    ):
        candidate = {**external, **changes}
        try:
            validate_setup_config(candidate)
        except ValueError:
            pass
        else:
            raise AssertionError(f"accepted invalid external config: {changes}")


def test_setup_file_requires_root_only_mode(tmp_path):
    config_file = tmp_path / "setup.json"
    config_file.write_text(json.dumps(valid_config()))
    config_file.chmod(0o644)
    try:
        read_setup_file(config_file)
    except ValueError:
        pass
    else:
        raise AssertionError("accepted world-readable setup secrets")


def test_wizard_rejects_missing_token_and_does_not_echo_secrets(tmp_path):
    state = State("one-time-secret", tmp_path, tmp_path / "pub", suggested_port=34567)
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(state))
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        url = f"http://127.0.0.1:{server.server_port}"
        with urlopen(url + "/") as response:
            page = response.read().decode()
        with urlopen(url + "/?") as response:
            assert response.status == 200
            assert response.read().decode() == page
        assert "long-admin-password-123" not in page
        assert 'id="platform_port" type="number" value="34567"' in page
        assert 'id="admin_username" value=' not in page
        assert 'id="db_username" value=' not in page
        request = Request(url + "/api/install", data=json.dumps(valid_config()).encode(),
                          headers={"Content-Type": "application/json"}, method="POST")
        try:
            urlopen(request)
        except HTTPError as exc:
            assert exc.code == 403
        else:
            raise AssertionError("install accepted without token")
        assert state.snapshot()["phase"] == "idle"
    finally:
        server.shutdown()
        server.server_close()


def test_install_worker_uses_private_config_and_runs_only_once(tmp_path):
    backend = tmp_path / "backend"
    backend.mkdir()
    installer = backend / "install.sh"
    installer.write_text('''#!/bin/bash
set -e
while [ "$#" -gt 0 ]; do
  if [ "$1" = --setup-config ]; then
    [ "$(stat -c %a "$2" 2>/dev/null || stat -f %Lp "$2")" = 600 ]
    grep -q 'platform_admin' "$2"
    echo 'install-complete'
    exit 0
  fi
  shift
done
exit 1
''')
    state = State("token", tmp_path, tmp_path / "pub", suggested_port=34567)
    assert state.start(valid_config())
    assert not state.start(valid_config())
    deadline = time.monotonic() + 5
    while state.snapshot()["phase"] == "running" and time.monotonic() < deadline:
        time.sleep(0.01)
    snapshot = state.snapshot()
    assert snapshot["phase"] == "succeeded"
    assert "install-complete" in snapshot["lines"]
    assert valid_config()["admin_password"] not in repr(snapshot)


def test_random_default_port_is_high_and_available():
    for _ in range(4):
        assert 20000 <= choose_platform_port() < 60000


def test_lan_ip_detection(monkeypatch):
    class Completed:
        stdout = json.dumps([{"ifname": "ens160", "operstate": "UP", "addr_info": [
            {"family": "inet", "local": "10.10.10.153"}]}])

    monkeypatch.setattr(wizard.subprocess, "run", lambda *_args, **_kwargs: Completed())
    assert wizard.detect_lan_ip() == "10.10.10.153"
    assert wizard.detect_lan_ip("10.10.10.153") == "10.10.10.153"
    try:
        wizard.detect_lan_ip("10.10.10.12")
    except SystemExit:
        pass
    else:
        raise AssertionError("accepted an unassigned listen IP")


def test_random_wizard_port_is_high_and_available():
    assert 20000 <= wizard.choose_wizard_port("127.0.0.1") < 60000


def test_wizard_home_accepts_query_string(tmp_path):
    handler_type = make_handler(State("token", tmp_path, tmp_path / "pub", suggested_port=34567))
    handler = object.__new__(handler_type)
    handler.path = "/?"
    handler.wfile = io.BytesIO()
    statuses = []
    handler.send_response = statuses.append
    handler.send_header = lambda *_args: None
    handler.end_headers = lambda: None
    handler.do_GET()
    assert statuses == [200]
    assert "微舱离线安装" in handler.wfile.getvalue().decode()
