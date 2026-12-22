"""Tests for durable, tenant-scoped API-key usage analytics."""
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
    assert one["totals"]["requests"] >= 1
    assert two["totals"]["requests"] >= 1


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


def test_anomaly_detector_creates_spike_and_blocked_burst_alerts():
    import hashlib
    from datetime import datetime, timedelta, timezone
    from uuid import uuid4

    suffix = uuid4().hex[:12]
    tenant_id = f"anomaly_test_{suffix}"
    db.create_user(f"anomaly_user_{suffix}", "test-password", tenant_id, ["user"])
    key = db.create_api_key(tenant_id)
    fingerprint = hashlib.sha256(db._hash_api_key(key).encode()).hexdigest()[:24]
    now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    with db.get_conn() as conn:
        for offset in range(10, 60, 5):
            stamp = (now - timedelta(minutes=offset)).isoformat()
            conn.execute(
                "INSERT INTO api_key_usage_buckets "
                "(tenant_id, key_fingerprint, bucket_start, requests, allowed_requests, blocked_requests) "
                "VALUES (?, ?, ?, 1, 1, 0)",
                (tenant_id, fingerprint, stamp),
            )
        recent_stamp = (now - timedelta(minutes=2)).isoformat()
        conn.execute(
            "INSERT INTO api_key_usage_buckets "
            "(tenant_id, key_fingerprint, bucket_start, requests, allowed_requests, blocked_requests) "
            "VALUES (?, ?, ?, 30, 5, 25)",
            (tenant_id, fingerprint, recent_stamp),
        )
    created = db.evaluate_api_key_anomalies(tenant_id)
    assert {item["alert_type"] for item in created} == {"request_spike", "blocked_request_burst"}
    listed = db.list_api_key_anomaly_alerts(tenant_id)
    assert len(listed) == 2
    assert all(item["key_fingerprint"] == fingerprint for item in listed)

def test_anomaly_alerts_are_deduplicated_and_tenant_scoped():
    import hashlib
    from datetime import datetime, timezone
    from uuid import uuid4

    tenant_id = f"dedupe_test_{uuid4().hex[:12]}"
    db.create_user(f"dedupe_user_{uuid4().hex[:12]}", "test-password", tenant_id, ["user"])
    key = db.create_api_key(tenant_id)
    fingerprint = hashlib.sha256(db._hash_api_key(key).encode()).hexdigest()[:24]
    db.record_api_key_usage(tenant_id, fingerprint, False)
    with db.get_conn() as conn:
        conn.execute(
            "UPDATE api_key_usage_buckets SET requests = 10, blocked_requests = 10, allowed_requests = 0 "
            "WHERE tenant_id = ? AND key_fingerprint = ? AND bucket_start = ?",
            (tenant_id, fingerprint, datetime.now(timezone.utc).replace(second=0, microsecond=0).isoformat()),
        )
    first = db.evaluate_api_key_anomalies(tenant_id)
    second = db.evaluate_api_key_anomalies(tenant_id)
    assert len(first) == 1
    assert second == []
    assert len(db.list_api_key_anomaly_alerts("tenant_2")) == 0


def test_anomaly_endpoints_are_admin_only_and_tenant_scoped():
    login = client.post("/auth/login", json={"username": "admin", "password": "admin123"})
    token = login.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    assert client.get("/auth/api-keys/anomalies", headers={"X-API-Key": "demo-api-key-tenant1"}).status_code == 403
    response = client.get("/auth/api-keys/anomalies", headers=headers)
    assert response.status_code == 200
    assert response.json()["tenant_id"] == "admin"
