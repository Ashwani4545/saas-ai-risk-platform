"""Tests for tenant-scoped API-key creation, quota changes and lifecycle."""
from fastapi.testclient import TestClient

from api.main import app
from core import db

client = TestClient(app)


def _admin_token():
    response = client.post(
        "/auth/login", json={"username": "admin", "password": "admin123"}
    )
    assert response.status_code == 200
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def _fingerprint(raw_key):
    return db._api_key_fingerprint(db._hash_api_key(raw_key))


def test_admin_can_create_list_and_update_custom_quota():
    headers = _admin_token()
    created = client.post(
        "/auth/api-keys",
        headers=headers,
        json={"permissions": ["read", "predict"], "rate_limit_per_minute": 7},
    )
    assert created.status_code == 200
    payload = created.json()
    raw_key = payload["api_key"]
    fingerprint = _fingerprint(raw_key)
    assert payload["rate_limit_per_minute"] == 7
    assert payload["permissions"] == ["read", "predict"]
    assert "sha256$" not in str(payload)

    listed = client.get("/auth/api-keys", headers=headers)
    assert listed.status_code == 200
    item = next(row for row in listed.json()["api_keys"] if row["fingerprint"] == fingerprint)
    assert item["rate_limit_per_minute"] == 7
    assert item["status"] == "active"
    assert "api_key" not in item
    assert "sha256$" not in str(item)

    updated = client.patch(
        f"/auth/api-keys/{fingerprint}",
        headers=headers,
        json={"rate_limit_per_minute": 23},
    )
    assert updated.status_code == 200
    assert db.get_api_key(raw_key)["rate_limit"] == 23


def test_api_key_management_is_tenant_scoped():
    headers = _admin_token()
    foreign_key = db.create_api_key("tenant_1", ["read"], rate_limit=9)
    foreign_fingerprint = _fingerprint(foreign_key)

    response = client.patch(
        f"/auth/api-keys/{foreign_fingerprint}",
        headers=headers,
        json={"rate_limit_per_minute": 30},
    )
    assert response.status_code == 404
    assert db.get_api_key(foreign_key)["rate_limit"] == 9


def test_revoke_and_rotate_preserve_security_and_quota():
    headers = _admin_token()
    raw_key = db.create_api_key("admin", ["read", "predict"], rate_limit=31)
    fingerprint = _fingerprint(raw_key)

    rotated = client.post(f"/auth/api-keys/{fingerprint}/rotate", headers=headers)
    assert rotated.status_code == 200
    replacement = rotated.json()["api_key"]
    replacement_data = db.get_api_key(replacement)
    assert replacement_data["permissions"] == "read,predict"
    assert replacement_data["rate_limit"] == 31
    assert db.get_api_key(raw_key) is None

    replacement_fingerprint = _fingerprint(replacement)
    revoked = client.delete(
        f"/auth/api-keys/{replacement_fingerprint}", headers=headers
    )
    assert revoked.status_code == 200
    assert db.get_api_key(replacement) is None

    listed = client.get("/auth/api-keys", headers=headers).json()["api_keys"]
    statuses = {item["fingerprint"]: item["status"] for item in listed}
    assert statuses[fingerprint] == "revoked"
    assert statuses[replacement_fingerprint] == "revoked"


def test_quota_and_permission_validation():
    headers = _admin_token()
    too_high = client.post(
        "/auth/api-keys",
        headers=headers,
        json={"permissions": ["read"], "rate_limit_per_minute": 100001},
    )
    assert too_high.status_code == 422

    unknown_permission = client.post(
        "/auth/api-keys",
        headers=headers,
        json={"permissions": ["root"], "rate_limit_per_minute": 10},
    )
    assert unknown_permission.status_code == 422

    duplicate_permission = client.post(
        "/auth/api-keys",
        headers=headers,
        json={"permissions": ["read", "read"], "rate_limit_per_minute": 10},
    )
    assert duplicate_permission.status_code == 422


def test_security_audit_events_are_tenant_scoped_and_never_include_key_material():
    headers = _admin_token()
    created = client.post(
        "/auth/api-keys",
        headers=headers,
        json={"permissions": ["read"], "rate_limit_per_minute": 17},
    )
    assert created.status_code == 200
    raw_key = created.json()["api_key"]

    own_events = client.get("/auth/audit-events", headers=headers)
    assert own_events.status_code == 200
    events = own_events.json()["events"]
    actions = [event["action"] for event in events]
    assert "auth.login.success" in actions
    assert "api_key.created" in actions
    assert raw_key not in str(events)

    db.record_security_audit_event(
        "tenant_1", "tenant-admin", "api_key.revoked", "0123456789abcdef"
    )
    refreshed = client.get("/auth/audit-events", headers=headers).json()["events"]
    assert all(event["tenant_id"] == "admin" for event in refreshed)
    assert not any(event["actor"] == "tenant-admin" for event in refreshed)


def test_security_audit_endpoint_bounds_pagination():
    headers = _admin_token()
    too_many = client.get("/auth/audit-events?limit=201", headers=headers)
    assert too_many.status_code == 422
    negative_offset = client.get("/auth/audit-events?offset=-1", headers=headers)
    assert negative_offset.status_code == 422



def test_expired_api_key_cannot_be_rotated():
    raw_key = db.create_api_key("tenant_1", ["read"], rate_limit=13)
    fingerprint = _fingerprint(raw_key)

    with db.get_conn() as conn:
        conn.execute(
            "UPDATE api_keys SET expires_at = ? WHERE api_key = ?",
            ("2000-01-01T00:00:00+00:00", db._hash_api_key(raw_key)),
        )

    assert db.rotate_api_key("tenant_1", fingerprint) is None
    with db.get_conn() as conn:
        row = conn.execute(
            "SELECT revoked_at FROM api_keys WHERE api_key = ?",
            (db._hash_api_key(raw_key),),
        ).fetchone()
    assert row["revoked_at"] is None
