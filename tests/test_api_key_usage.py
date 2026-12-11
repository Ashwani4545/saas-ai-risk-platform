"""Tests for durable, tenant-scoped API-key usage analytics."""
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from api.main import app
from core import db


client = TestClient(app)


def test_usage_aggregation_counts_allowed_and_blocked_requests():
    raw_key = db.create_api_key("tenant_1", rate_limit=12)
    stored = db._hash_api_key(raw_key)
    fingerprint = __import__("hashlib").sha256(stored.encode("utf-8")).hexdigest()[:24]

    db.record_api_key_usage("tenant_1", fingerprint, True)
    db.record_api_key_usage("tenant_1", fingerprint, True)
    db.record_api_key_usage("tenant_1", fingerprint, False)

    report = db.get_api_key_usage_analytics("tenant_1", window_hours=24)
    key = next(item for item in report["api_keys"] if item["fingerprint"] == fingerprint)

    assert key["requests"] == 3
    assert key["allowed_requests"] == 2
    assert key["blocked_requests"] == 1
    assert key["rate_limit_per_minute"] == 12
    assert key["current_minute_requests"] == 3
    assert key["remaining_this_minute"] == 9
    assert report["totals"]["requests"] >= 3


def test_usage_analytics_never_crosses_tenant_boundaries():
    key_one = db.create_api_key("tenant_1")
    key_two = db.create_api_key("tenant_2")
    fp_one = __import__("hashlib").sha256(db._hash_api_key(key_one).encode()).hexdigest()[:24]
    fp_two = __import__("hashlib").sha256(db._hash_api_key(key_two).encode()).hexdigest()[:24]
    db.record_api_key_usage("tenant_1", fp_one, True)
    db.record_api_key_usage("tenant_2", fp_two, False)

    one = db.get_api_key_usage_analytics("tenant_1")
    two = db.get_api_key_usage_analytics("tenant_2")
    assert all(item["fingerprint"] != fp_two for item in one["api_keys"])
    assert all(item["fingerprint"] != fp_one for item in two["api_keys"])
    assert one["totals"]["requests"] == 1
    assert two["totals"]["requests"] == 1


def test_usage_analytics_api_is_admin_only_and_tenant_scoped():
    login = client.post(
        "/auth/login", json={"username": "admin", "password": "admin123"}
    )
    assert login.status_code == 200
    token = login.json()["access_token"]

    denied = client.get("/auth/api-keys/usage", headers={"X-API-Key": "demo-api-key-tenant1"})
    allowed = client.get(
        "/auth/api-keys/usage?window_hours=24",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert denied.status_code == 403
    assert allowed.status_code == 200
    assert allowed.json()["tenant_id"] == "admin"
    assert isinstance(allowed.json()["api_keys"], list)


def test_usage_analytics_rejects_invalid_window_and_limit():
    login = client.post(
        "/auth/login", json={"username": "admin", "password": "admin123"}
    )
    token = login.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    assert client.get("/auth/api-keys/usage?window_hours=721", headers=headers).status_code == 422
    assert client.get("/auth/api-keys/usage?limit=101", headers=headers).status_code == 422
