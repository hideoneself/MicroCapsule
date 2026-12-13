import importlib.util
import json
from pathlib import Path

import pytest

import test_integration as env
from app.api import managed_api
from app.services.auth import create_app_access_token
from app.services.managed_api import MYSQL_ADAPTER_PATH, MYSQL_READER_VERSION, MYSQL_ROWS, LeaseStore, QueryLease, validate_scope

APP_URL = f"/api/managed/mysql-reader/{MYSQL_ROWS}"
ADMIN_URL = "/api/admin/managed-apis"
REDEEM_URL = f"/api/internal/managed-api/{MYSQL_ROWS}/redeem"
SCOPE = {"table": "orders", "columns": ["id"], "filters": [{"column": "department", "op": "eq", "value": "sales"}]}


def test_lease_expires_and_can_be_used_only_once():
    now = [10]
    leases = LeaseStore(lambda: now[0])
    lease = QueryLease(SCOPE, 1, 25)
    assert validate_scope(SCOPE) == SCOPE
    with pytest.raises(ValueError):
        validate_scope({**SCOPE, "filters": [{"column": "id", "op": "raw", "value": "1=1"}]})
    token = leases.issue(lease)
    assert leases.redeem(token) == lease
    assert leases.redeem(token) is None
    token = leases.issue(lease)
    now[0] += 16
    assert leases.redeem(token) is None


@pytest.fixture()
def api_fixture(monkeypatch):
    monkeypatch.setattr(managed_api.settings, "docker_enabled", False)
    env.Base.metadata.drop_all(env.engine)
    env.init_db()
    with env.SessionLocal() as db:
        admin, member, other = [
            env.User(username=name, role=role, password_changed=True, _password_hash="unused")
            for name, role in (("api_admin", "admin"), ("api_member", "user"), ("api_other", "user"))
        ]
        db.add_all([admin, member, other])
        db.flush()
        db.add(env.MicroApp(app_id="mysql-reader", name="MySQL", version=MYSQL_READER_VERSION,
                            owner_id=admin.id, storage_path=str(env.ROOT), status="running", port=5500))
        db.commit()
        user_id = member.id
        headers = [{"Authorization": "Bearer " + env.issue_platform_token(db, user)} for user in (admin, member, other)]
    client = env.TestClient(env.main.app, client=("127.0.0.1", 1234))
    try:
        yield client, headers, user_id
    finally:
        client.close()


def test_admin_grants_data_scope_and_revokes_without_page_access(api_fixture, monkeypatch, tmp_path):
    client, (admin, member, other), user_id = api_fixture
    grant_url = f"{ADMIN_URL}/mysql-reader/{MYSQL_ROWS}/grants/{user_id}"
    assert client.get('/api/managed/access', headers=admin).json()['allowed'] is True
    assert client.get('/api/managed/access', headers=member).json()['allowed'] is False
    assert client.get(ADMIN_URL, headers=member).status_code == 403
    assert client.get(ADMIN_URL, headers=admin).json()["grants"] == []
    assert client.get(APP_URL, headers=member).status_code == 403
    assert client.put(grant_url, headers=admin, json={"scope": SCOPE}).status_code == 200
    own = client.get('/api/managed/access', headers=member).json()
    assert own['allowed'] is True
    assert [(item['app_id'], item['operation'], item['permission']) for item in own['items']] == [
        ('mysql-reader', MYSQL_ROWS, 'granted')]
    assert client.get('/api/managed/access', headers=other).json()['allowed'] is False
    assert client.get(APP_URL, headers=other).status_code == 403

    reader_path = Path(__file__).resolve().parents[2] / "microapps/mysql-reader"
    monkeypatch.syspath_prepend(str(reader_path))
    spec = importlib.util.spec_from_file_location("managed_mysql_reader", reader_path / "main.py")
    reader = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(reader)
    config = tmp_path / "runtime_config.json"
    config.write_text(json.dumps({"mysql": {
        "host": "localhost", "port": 3306, "user": "fixture", "password": "", "database": "test",
    }}))
    adapter = reader.create_app(runtime_path=config).test_client()
    seen = []

    def resolve(path, bearer, method):
        assert path == REDEEM_URL and method == "POST"
        response = client.post(path, headers={"Authorization": bearer})
        return response.json() if response.status_code == 200 else None

    def read_page(cfg, table, page, size, scope):
        seen.append((table, page, size, scope))
        return {"columns": [{"name": "id"}], "rows": [["7"]], "has_more": False}

    def call_adapter(port, token, path):
        assert port == 5500 and path == MYSQL_ADAPTER_PATH
        headers = {"Authorization": f"Bearer {token}"}
        response = adapter.get(MYSQL_ADAPTER_PATH, headers=headers)
        assert response.status_code == 200
        assert adapter.get(MYSQL_ADAPTER_PATH, headers=headers).status_code == 401
        return response.json

    monkeypatch.setattr(reader, "platform_json", resolve)
    monkeypatch.setattr(reader.db, "read_page", read_page)
    monkeypatch.setattr(managed_api, "_read_rows", call_adapter)
    ordinary = create_app_access_token({"id": user_id}, "mysql-reader")
    assert adapter.get(MYSQL_ADAPTER_PATH, headers={"Authorization": f"Bearer {ordinary}"}).status_code == 401
    assert client.get(APP_URL + "?page=1&page=2", headers=member).status_code == 422
    assert client.get(APP_URL + "?table=secret", headers=member).status_code == 422
    result = client.get(APP_URL + "?size=2", headers=member)
    assert result.status_code == 200
    assert result.json()["rows"] == [["7"]]
    assert result.headers["Cache-Control"] == "no-store"
    assert seen == [("orders", 1, 2, {"columns": ["id"], "filters": SCOPE["filters"]})]

    assert client.delete(grant_url, headers=admin).json() == {"revoked": True}
    assert client.get('/api/managed/access', headers=member).json()['allowed'] is False
    assert client.get(APP_URL, headers=member).status_code == 403
    records = client.get(ADMIN_URL, headers=admin).json()["audit"]
    assert any(item["action"] == "invoke" and item["result"] == "success" for item in records)
    assert any(item["action"] == "revoke" and item["target_user_id"] == user_id for item in records)


def test_catalog_and_grants_work_across_applications_and_operations(api_fixture, monkeypatch, tmp_path):
    client, (admin, member, _other), user_id = api_fixture
    monkeypatch.setattr(managed_api.settings, "apps_dir", str(tmp_path))
    with env.SessionLocal() as db:
        owner = db.query(env.User).filter_by(username="api_admin").one()
        for number, app_id in enumerate(("work-reports", "quality-reports")):
            folder = tmp_path / app_id
            folder.mkdir()
            (folder / "managed_apis.json").write_text(json.dumps({"version": "1.0", "operations": [
                {"id": "summary", "label": "Summary"}, {"id": "detail", "label": "Detail"}
            ]}))
            db.add(env.MicroApp(app_id=app_id, name=app_id, version="1.0", owner_id=owner.id,
                                storage_path=str(folder), status="running", port=5501 + number))
        db.commit()

    catalog = client.get(ADMIN_URL, headers=admin).json()["apps"]
    assert {item["app_id"] for item in catalog} == {"mysql-reader", "work-reports", "quality-reports"}
    for app in catalog:
        if app["app_id"].endswith("-reports"):
            assert {item["operation"] for item in app["operations"]} == {"summary", "detail"}

    path = f"{ADMIN_URL}/work-reports/summary/grants/{user_id}"
    assert client.put(path, headers=admin, json={"scope": {}}).status_code == 200

    def upstream(port, token, adapter_path):
        assert port == 5501 and adapter_path == "/__microcapsule_api__/v1/summary"
        headers = {"Authorization": "Bearer " + token}
        assert client.post("/api/internal/managed-api/quality-reports/summary/redeem", headers=headers).status_code == 401
        assert client.post("/api/internal/managed-api/work-reports/detail/redeem", headers=headers).status_code == 401
        assert client.post("/api/internal/managed-api/work-reports/summary/redeem", headers=headers).status_code == 200
        return {"total": 7}

    monkeypatch.setattr(managed_api, "_read_rows", upstream)
    assert client.get("/api/managed/work-reports/summary", headers=member).json() == {"total": 7}
    assert client.get("/api/managed/work-reports/detail", headers=member).status_code == 403
    assert client.get("/api/managed/quality-reports/summary", headers=member).status_code == 403
    assert client.delete(path, headers=admin).json()["revoked"]
    assert client.get("/api/managed/work-reports/summary", headers=member).status_code == 403


def test_readiness_probe_requires_management_and_does_not_change_runtime(api_fixture, monkeypatch):
    from app.api import apps

    client, (admin, member, _other), _user_id = api_fixture
    endpoint = "/api/apps/mysql-reader/health-check"
    assert client.post(endpoint, headers=member).status_code == 403
    assert client.post(endpoint, headers=admin).status_code == 409
    with env.SessionLocal() as db:
        reader = db.query(env.MicroApp).filter_by(app_id="mysql-reader").one()
        reader.health_path = "/health"
        reader.restart_count = 1
        db.commit()
    calls = []
    monkeypatch.setattr(apps, "probe_health", lambda port, path: calls.append((port, path)) or False)
    response = client.post(endpoint, headers=admin)
    assert response.status_code == 200
    assert response.json()["healthy"] is False
    assert calls == [(5500, "/health")]
    with env.SessionLocal() as db:
        reader = db.query(env.MicroApp).filter_by(app_id="mysql-reader").one()
        assert reader.status == "running" and reader.restart_count == 1
