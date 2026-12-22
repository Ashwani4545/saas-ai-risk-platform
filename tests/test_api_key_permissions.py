"""Permission enforcement tests for API-key principals."""
from fastapi.testclient import TestClient
from uuid import uuid4

from api.main import app
from core import db

client = TestClient(app)


def _key_header(permissions):
    key = db.create_api_key("tenant_1", permissions, rate_limit=100)
    return {"X-API-Key": key}


def test_read_scope_allows_reads_but_blocks_writes():
    headers = _key_header(["read"])

    allowed = client.get("/products/alerts", headers=headers)
    denied = client.post(
        "/products/register",
        json={"product_name": "Permission Test Product"},
        headers=headers,
    )

    assert allowed.status_code == 200
    assert denied.status_code == 403
    assert denied.json()["detail"] == "Permission 'write' required"


def test_predict_scope_does_not_grant_read_or_write():
    headers = _key_header(["predict"])

    denied_read = client.get("/products/alerts", headers=headers)
    denied_write = client.post(
        "/products/register",
        json={"product_name": "Predict Only Product"},
        headers=headers,
    )

    assert denied_read.status_code == 403
    assert denied_write.status_code == 403


def test_write_scope_allows_product_registration_but_not_analytics_reads():
    headers = _key_header(["write"])

    created = client.post(
        "/products/register",
        json={"product_name": "Writable Product"},
        headers=headers,
    )
    denied_read = client.get("/products/alerts", headers=headers)

    assert created.status_code == 200
    assert denied_read.status_code == 403


def test_managed_key_creation_accepts_write_scope():
    login = client.post(
        "/auth/login", json={"username": "admin", "password": "admin123"}
    )
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    response = client.post(
        "/auth/api-keys",
        headers=headers,
        json={"permissions": ["read", "write"], "rate_limit_per_minute": 50},
    )

    assert response.status_code == 200
    assert response.json()["permissions"] == ["read", "write"]
    assert db.get_api_key(response.json()["api_key"])["permissions"] == "read,write"


def test_builtin_jwt_user_role_is_read_only():
    login = client.post(
        "/auth/login", json={"username": "user1", "password": "user123"}
    )
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    allowed = client.get("/products/alerts", headers=headers)
    denied = client.post(
        "/products/register",
        json={"product_name": "JWT Read Only Product"},
        headers=headers,
    )

    assert allowed.status_code == 200
    assert denied.status_code == 403


def test_read_only_api_key_cannot_call_prediction_endpoint():
    key = db.create_api_key("tenant_1", permissions=["read"])
    response = client.post("/predict", json={"user_id": 1}, headers={"X-API-Key": key})
    assert response.status_code == 403
    assert "predict" in response.json()["detail"]


def test_predict_only_api_key_cannot_read_customer_features():
    key = db.create_api_key("tenant_1", permissions=["predict"])
    response = client.get("/features/1", headers={"X-API-Key": key})
    assert response.status_code == 403
    assert "read" in response.json()["detail"]


def test_read_permission_allows_tenant_scoped_feature_read():
    key = db.create_api_key("tenant_1", permissions=["read"])
    response = client.get("/features/1", headers={"X-API-Key": key})
    assert response.status_code == 200


def test_api_key_secret_responses_are_never_cacheable():
    login = client.post(
        "/auth/login", json={"username": "admin", "password": "admin123"}
    )
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    created = client.post(
        "/auth/api-keys",
        headers=headers,
        json={"permissions": ["read"], "rate_limit_per_minute": 25},
    )
    assert created.status_code == 200
    assert created.headers["cache-control"] == "no-store"
    assert created.headers["pragma"] == "no-cache"

    listed = client.get("/auth/api-keys", headers=headers)
    assert listed.status_code == 200
    assert created.json()["api_key"] not in listed.text


def test_expired_api_key_is_rejected_during_authentication():
    key = db.create_api_key("tenant_1", permissions=["read"], expires_in_days=1)
    digest = db._hash_api_key(key)
    with db.get_conn() as conn:
        conn.execute(
            "UPDATE api_keys SET expires_at = ? WHERE api_key = ?",
            ("2000-01-01T00:00:00+00:00", digest),
        )
    response = client.get("/products/alerts", headers={"X-API-Key": key})
    assert response.status_code == 401


def test_api_key_metadata_exposes_expiration_without_secret():
    key = db.create_api_key("tenant_1", permissions=["read"], expires_in_days=30)
    fingerprint = db._api_key_fingerprint(db._hash_api_key(key))
    metadata = next(item for item in db.list_api_keys("tenant_1") if item["fingerprint"] == fingerprint)
    assert metadata["expires_at"] is not None
    assert metadata["status"] == "active"
    assert key not in str(metadata)


def test_admin_can_update_api_key_permissions_and_quota():
    suffix = uuid4().hex[:12]
    tenant_id = f"key_admin_{suffix}"
    username = f"key_admin_user_{suffix}"
    db.create_user(username, "test-password", tenant_id, ["admin"])
    key = db.create_api_key(tenant_id, permissions=["read"], rate_limit=25)
    fingerprint = db._api_key_fingerprint(db._hash_api_key(key))
    login = client.post("/auth/login", json={"username": username, "password": "test-password"})
    assert login.status_code == 200
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    response = client.patch(
        f"/auth/api-keys/{fingerprint}",
        headers=headers,
        json={"permissions": ["read", "predict"], "rate_limit_per_minute": 75},
    )
    assert response.status_code == 200
    stored = db.get_api_key(key)
    assert stored["permissions"] == "read,predict"
    assert stored["rate_limit"] == 75


def test_api_key_permission_update_rejects_unknown_scopes():
    key = db.create_api_key("tenant_1", permissions=["read"])
    fingerprint = db._api_key_fingerprint(db._hash_api_key(key))
    login = client.post("/auth/login", json={"username": "admin", "password": "admin123"})
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    response = client.patch(
        f"/auth/api-keys/{fingerprint}", headers=headers,
        json={"permissions": ["read", "root"]},
    )
    assert response.status_code == 422
    assert db.get_api_key(key)["permissions"] == "read"
