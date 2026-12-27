"""Tests for the product authenticity / fraud detection domain."""

import pytest
from fastapi.testclient import TestClient

from api.main import app
from product_auth.scan_service import haversine_km, compute_scan_features, apply_location_anomaly_rule
import product_auth.qr_service as qr_service
from product_auth.qr_service import generate_serial, generate_qr_svg, sign_product_identity
from core import db

client = TestClient(app)


def test_local_demo_tenant_key_has_product_write_scope():
    key = db.get_api_key("demo-api-key-tenant1")
    assert key is not None
    assert "write" in key["permissions"].split(",")
AUTH_1 = {"X-API-Key": "demo-api-key-tenant1"}
AUTH_2 = {"X-API-Key": "demo-api-key-tenant2"}

DELHI = (28.6139, 77.2090)
MUMBAI = (19.0760, 72.8777)


class TestHaversine:
    def test_same_point_is_zero_distance(self):
        assert haversine_km(*DELHI, *DELHI) == 0

    def test_delhi_mumbai_known_distance(self):
        # real-world distance is ~1150km - loose bound, just sanity checking the formula
        d = haversine_km(*DELHI, *MUMBAI)
        assert 1000 < d < 1300


class TestQRGeneration:
    def test_serial_is_unique(self):
        serials = {generate_serial() for _ in range(50)}
        assert len(serials) == 50

    def test_qr_svg_is_valid_svg(self):
        svg = generate_qr_svg(generate_serial(), "tenant_1")
        assert svg.strip().startswith("<?xml")
        assert "<svg" in svg

    def test_qr_encodes_public_browser_verification_url(self, monkeypatch):
        captured = {}

        class FakeImage:
            def save(self, buffer):
                buffer.write(b"<svg></svg>")

        def fake_make(payload, **kwargs):
            captured["payload"] = payload
            return FakeImage()

        monkeypatch.setattr(qr_service, "PUBLIC_VERIFICATION_BASE_URL", "https://verify.example.test")
        monkeypatch.setattr(qr_service.qrcode, "make", fake_make)
        generate_qr_svg("PRD-ABC123", "tenant_1")

        assert captured["payload"] == (
            "https://verify.example.test/verify/tenant_1/PRD-ABC123"
            f"?sig={sign_product_identity('PRD-ABC123', 'tenant_1')}"
        )


class TestLocationAnomalyRule:
    def test_impossible_travel_overrides_low_model_risk(self):
        result = apply_location_anomaly_rule(
            0.08, 0, {"max_travel_speed_kmh": 1200.0}
        )
        assert result["risk_score"] == 0.95
        assert result["risk_class"] == 1
        assert result["location_anomaly_detected"] is True
        assert result["risk_override_applied"] is True

    def test_normal_travel_preserves_model_assessment(self):
        result = apply_location_anomaly_rule(
            0.21, 0, {"max_travel_speed_kmh": 80.0}
        )
        assert result["risk_score"] == 0.21
        assert result["risk_class"] == 0
        assert result["location_anomaly_detected"] is False
        assert result["risk_override_applied"] is False


class TestScanFeatures:
    def test_no_history_returns_zeroed_features(self):
        features = compute_scan_features("PRD-NONEXISTENT", "tenant_1")
        assert features["scan_count"] == 0

    def test_impossible_travel_detected(self):
        db.create_product("PRD-FEATTEST1", "tenant_1", "Test Item")
        db.record_scan("PRD-FEATTEST1", "tenant_1", *DELHI)
        db.record_scan("PRD-FEATTEST1", "tenant_1", *MUMBAI)
        features = compute_scan_features("PRD-FEATTEST1", "tenant_1")
        # two scans inserted back-to-back (seconds apart) 1000+km away from
        # each other implies an enormous, physically impossible speed
        assert features["max_travel_speed_kmh"] > 900


class TestTenantScopedProductIdentity:
    def test_same_serial_can_exist_in_different_tenants(self):
        serial = generate_serial()
        first = db.create_product(serial, "tenant_1", "Tenant One Product")
        second = db.create_product(serial, "tenant_2", "Tenant Two Product")

        assert first["serial"] == second["serial"] == serial
        assert db.get_product(serial, "tenant_1")["product_name"] == "Tenant One Product"
        assert db.get_product(serial, "tenant_2")["product_name"] == "Tenant Two Product"

        db.record_scan(serial, "tenant_1", *DELHI)
        db.record_scan(serial, "tenant_2", *MUMBAI)
        assert len(db.get_scan_history(serial, "tenant_1")) == 1
        assert len(db.get_scan_history(serial, "tenant_2")) == 1

    def test_duplicate_serial_within_same_tenant_is_rejected(self):
        serial = generate_serial()
        db.create_product(serial, "tenant_1", "Original")
        import sqlite3
        with pytest.raises(sqlite3.IntegrityError):
            db.create_product(serial, "tenant_1", "Duplicate")


class TestRegisterProductEndpoint:
    def test_requires_auth(self):
        response = client.post("/products/register", json={"product_name": "Test Shoe"})
        assert response.status_code == 401

    def test_register_returns_serial_and_qr(self):
        response = client.post("/products/register", json={"product_name": "Test Shoe"}, headers=AUTH_1)
        assert response.status_code == 200
        data = response.json()
        assert data["product"]["product_name"] == "Test Shoe"
        assert data["product"]["tenant_id"] == "tenant_1"
        assert "<svg" in data["qr_svg"]


class TestPublicProductVerificationEndpoint:
    def test_registered_product_opens_public_verification_page(self):
        reg = client.post("/products/register", json={"product_name": "Sneaker"}, headers=AUTH_1).json()
        serial = reg["product"]["serial"]

        response = client.get(f"/verify/tenant_1/{serial}", params={"sig": sign_product_identity(serial, "tenant_1")})

        assert response.status_code == 200
        assert "Product registered" in response.text
        assert "Sneaker" in response.text

    def test_unknown_serial_is_not_verified(self):
        response = client.get(
            "/verify/tenant_1/PRD-UNKNOWN",
            params={"sig": sign_product_identity("PRD-UNKNOWN", "tenant_1")},
        )

        assert response.status_code == 404
        assert "Product not verified" in response.text


    def test_public_verification_requires_valid_signature(self):
        reg = client.post("/products/register", json={"product_name": "Signed Watch"}, headers=AUTH_1).json()
        serial = reg["product"]["serial"]
        signature = sign_product_identity(serial, "tenant_1")

        valid = client.get(f"/verify/tenant_1/{serial}", params={"sig": signature})
        missing = client.get(f"/verify/tenant_1/{serial}")
        tampered = client.get(f"/verify/tenant_1/{serial}", params={"sig": "0" * 64})

        assert valid.status_code == 200
        assert "Product registered" in valid.text
        assert missing.status_code == 404
        assert tampered.status_code == 404


class TestScanEndpoint:
    def test_requires_auth(self):
        response = client.post("/scan", json={"serial": "PRD-X", "latitude": 1.0, "longitude": 1.0})
        assert response.status_code == 401

    def test_unregistered_serial_is_flagged_unverified(self):
        response = client.post(
            "/scan", json={"serial": "PRD-DOES-NOT-EXIST", "latitude": 1.0, "longitude": 1.0}, headers=AUTH_1
        )
        assert response.status_code == 200
        data = response.json()
        assert data["verified"] is False
        assert data["risk_class"] == 1

    def test_registered_product_scan_returns_risk_assessment(self):
        reg = client.post("/products/register", json={"product_name": "Sneaker"}, headers=AUTH_1).json()
        serial = reg["product"]["serial"]

        response = client.post(
            "/scan", json={"serial": serial, "latitude": DELHI[0], "longitude": DELHI[1]}, headers=AUTH_1
        )
        assert response.status_code == 200
        data = response.json()
        assert data["verified"] is True
        assert 0 <= data["risk_score"] <= 1
        assert "explanation" in data
        assert data["generated_by"] in ("llm", "template_fallback")

    def test_impossible_travel_flagged_high_risk(self):
        reg = client.post("/products/register", json={"product_name": "Watch"}, headers=AUTH_1).json()
        serial = reg["product"]["serial"]

        client.post("/scan", json={"serial": serial, "latitude": DELHI[0], "longitude": DELHI[1]}, headers=AUTH_1)
        response = client.post(
            "/scan", json={"serial": serial, "latitude": MUMBAI[0], "longitude": MUMBAI[1]}, headers=AUTH_1
        )
        data = response.json()
        # two scans, ~1150km apart, seconds apart in wall-clock test time -
        # should read as high risk under the impossible-travel signal
        assert data["risk_class"] == 1
        assert data["location_anomaly_detected"] is True
        assert data["risk_override_applied"] is True

    def test_cannot_scan_another_tenants_product(self):
        reg = client.post("/products/register", json={"product_name": "Bag"}, headers=AUTH_1).json()
        serial = reg["product"]["serial"]

        response = client.post(
            "/scan", json={"serial": serial, "latitude": DELHI[0], "longitude": DELHI[1]}, headers=AUTH_2
        )
        data = response.json()
        assert data["verified"] is False


class TestTenantScanAnalyticsEndpoint:
    def test_requires_auth(self):
        response = client.get("/products/scan-analytics")
        assert response.status_code == 401

    def test_analytics_are_tenant_scoped_and_count_repeats(self):
        reg = client.post(
            "/products/register", json={"product_name": "Analytics Test Item"}, headers=AUTH_1
        ).json()
        serial = reg["product"]["serial"]
        # Seed these two scan events directly so this analytics test is
        # independent of fraud-model behavior and unrelated endpoint fixtures.
        db.record_scan(serial, "tenant_1", DELHI[0], DELHI[1])
        db.record_scan(serial, "tenant_1", MUMBAI[0], MUMBAI[1])

        own = client.get("/products/scan-analytics?window_hours=24&limit=100", headers=AUTH_1)
        other = client.get("/products/scan-analytics?window_hours=24&limit=100", headers=AUTH_2)

        assert own.status_code == 200
        payload = own.json()
        assert payload["tenant_id"] == "tenant_1"
        assert payload["summary"]["total_scans"] >= 2
        assert payload["summary"]["repeated_products"] >= 1
        assert any(item["serial"] == serial for item in payload["repeated_products"])
        assert other.status_code == 200
        assert other.json()["tenant_id"] == "tenant_2"
        assert all(item["serial"] != serial for item in other.json()["repeated_products"])

    def test_rejects_out_of_range_window_and_limit(self):
        bad_window = client.get("/products/scan-analytics?window_hours=721", headers=AUTH_1)
        bad_limit = client.get("/products/scan-analytics?limit=101", headers=AUTH_1)
        assert bad_window.status_code == 422
        assert bad_limit.status_code == 422


class TestProductHistoryEndpoint:
    def test_requires_auth(self):
        response = client.get("/products/PRD-X/history")
        assert response.status_code == 401

    def test_history_scoped_to_owning_tenant(self):
        reg = client.post("/products/register", json={"product_name": "Cap"}, headers=AUTH_1).json()
        serial = reg["product"]["serial"]
        client.post("/scan", json={"serial": serial, "latitude": DELHI[0], "longitude": DELHI[1]}, headers=AUTH_1)

        own = client.get(f"/products/{serial}/history", headers=AUTH_1)
        other = client.get(f"/products/{serial}/history", headers=AUTH_2)

        assert own.status_code == 200
        assert len(own.json()["history"]) >= 1
        assert other.status_code == 404



class TestPersistentProductAlerts:
    def test_unregistered_scan_creates_tenant_scoped_alert(self):
        response = client.post(
            "/scan",
            json={"serial": "PRD-UNKNOWN-ALERT", "latitude": DELHI[0], "longitude": DELHI[1]},
            headers=AUTH_1,
        )
        assert response.status_code == 200
        assert response.json()["alert"]["alert_type"] == "unregistered_serial"

        own = client.get("/products/alerts", headers=AUTH_1)
        other = client.get("/products/alerts", headers=AUTH_2)
        assert any(a["serial"] == "PRD-UNKNOWN-ALERT" for a in own.json()["alerts"])
        assert all(a["serial"] != "PRD-UNKNOWN-ALERT" for a in other.json()["alerts"])

    def test_impossible_travel_creates_critical_alert(self):
        reg = client.post(
            "/products/register", json={"product_name": "Alert Test Watch"}, headers=AUTH_1
        ).json()
        serial = reg["product"]["serial"]
        client.post(
            "/scan", json={"serial": serial, "latitude": DELHI[0], "longitude": DELHI[1]},
            headers=AUTH_1,
        )
        response = client.post(
            "/scan", json={"serial": serial, "latitude": MUMBAI[0], "longitude": MUMBAI[1]},
            headers=AUTH_1,
        )
        assert response.status_code == 200
        assert response.json()["alert"]["severity"] == "critical"
        assert response.json()["alert"]["status"] == "open"

    def test_alert_status_can_be_updated_only_by_owning_tenant(self):
        created = db.create_product_scan_alert(
            tenant_id="tenant_1",
            serial="PRD-ALERT-STATUS",
            alert_type="test",
            severity="high",
            risk_score=0.85,
            message="Test alert",
            details={"source": "unit_test"},
        )
        alert_id = created["id"]

        denied = client.patch(
            f"/products/alerts/{alert_id}", json={"status": "resolved"}, headers=AUTH_2
        )
        updated = client.patch(
            f"/products/alerts/{alert_id}", json={"status": "acknowledged"}, headers=AUTH_1
        )
        assert denied.status_code == 404
        assert updated.status_code == 200
        assert updated.json()["alert"]["status"] == "acknowledged"

    def test_alert_status_rejects_invalid_transition_value(self):
        created = db.create_product_scan_alert(
            tenant_id="tenant_1",
            serial="PRD-ALERT-INVALID",
            alert_type="test",
            severity="high",
            risk_score=0.85,
            message="Test alert",
            details={},
        )
        response = client.patch(
            f"/products/alerts/{created['id']}",
            json={"status": "deleted"},
            headers=AUTH_1,
        )
        assert response.status_code == 422



class TestProductAlertDeduplication:
    def test_matching_active_alerts_are_coalesced_and_counted(self):
        first = db.create_product_scan_alert(
            tenant_id="tenant_1",
            serial="PRD-DEDUP-001",
            alert_type="impossible_travel",
            severity="high",
            risk_score=0.88,
            message="Travel anomaly",
            details={"speed": 950},
            dedup_window_minutes=30,
        )
        second = db.create_product_scan_alert(
            tenant_id="tenant_1",
            serial="PRD-DEDUP-001",
            alert_type="impossible_travel",
            severity="critical",
            risk_score=0.97,
            message="Travel anomaly",
            details={"speed": 1200},
            dedup_window_minutes=30,
        )

        assert first["id"] == second["id"]
        assert second["deduplicated"] is True
        assert second["occurrence_count"] == 2
        assert second["severity"] == "critical"
        assert second["risk_score"] == 0.97
        assert second["details"]["speed"] == 1200

    def test_deduplication_never_crosses_tenants(self):
        first = db.create_product_scan_alert(
            tenant_id="tenant_1",
            serial="PRD-DEDUP-002",
            alert_type="high_scan_risk",
            severity="high",
            risk_score=0.84,
            message="Risk",
            details={},
            dedup_window_minutes=30,
        )
        other = db.create_product_scan_alert(
            tenant_id="tenant_2",
            serial="PRD-DEDUP-002",
            alert_type="high_scan_risk",
            severity="high",
            risk_score=0.84,
            message="Risk",
            details={},
            dedup_window_minutes=30,
        )
        assert first["id"] != other["id"]
        assert other["deduplicated"] is False

    def test_zero_window_disables_deduplication(self):
        args = {
            "tenant_id": "tenant_1",
            "serial": "PRD-DEDUP-003",
            "alert_type": "high_scan_risk",
            "severity": "high",
            "risk_score": 0.84,
            "message": "Risk",
            "details": {},
            "dedup_window_minutes": 0,
        }
        first = db.create_product_scan_alert(**args)
        second = db.create_product_scan_alert(**args)
        assert first["id"] != second["id"]


class TestProductAlertNotificationOutbox:
    def test_alert_creates_pending_notification_for_owning_tenant(self):
        alert = db.create_product_scan_alert(
            tenant_id="tenant_1", serial="PRD-NOTIFY-001",
            alert_type="unregistered_serial", severity="critical",
            risk_score=1.0, message="Unknown serial", details={"source": "test"},
            dedup_window_minutes=0,
        )
        own = client.get("/products/notifications", headers=AUTH_1)
        other = client.get("/products/notifications", headers=AUTH_2)
        assert own.status_code == 200
        assert any(n["alert_id"] == alert["id"] for n in own.json()["notifications"])
        assert all(n["alert_id"] != alert["id"] for n in other.json()["notifications"])

    def test_tenant_can_set_critical_only_threshold(self):
        changed = client.patch(
            "/products/notification-settings",
            json={"enabled": True, "min_severity": "critical"},
            headers=AUTH_1,
        )
        assert changed.status_code == 200
        assert changed.json()["min_severity"] == "critical"
        filtered = db.create_product_scan_alert(
            tenant_id="tenant_1", serial="PRD-NOTIFY-002",
            alert_type="high_scan_risk", severity="high",
            risk_score=0.86, message="High risk", details={},
            dedup_window_minutes=0,
        )
        notifications = client.get("/products/notifications", headers=AUTH_1).json()["notifications"]
        assert all(n["alert_id"] != filtered["id"] for n in notifications)

    def test_notification_preferences_are_tenant_scoped(self):
        changed = client.patch(
            "/products/notification-settings",
            json={"enabled": False, "min_severity": "high"},
            headers=AUTH_1,
        )
        assert changed.status_code == 200
        assert changed.json()["enabled"] is False
        other = client.get("/products/notification-settings", headers=AUTH_2)
        assert other.status_code == 200
        assert other.json()["enabled"] is True

    def test_notification_settings_reject_invalid_severity(self):
        response = client.patch(
            "/products/notification-settings",
            json={"enabled": True, "min_severity": "low"},
            headers=AUTH_1,
        )
        assert response.status_code == 422


class TestProductAlertEmailDelivery:
    def test_notification_worker_marks_successful_delivery(self):
        from notifications.worker import process_notification_batch

        db.update_product_alert_notification_settings(
            "tenant_1", True, "high", "ops@example.com"
        )
        alert = db.create_product_scan_alert(
            tenant_id="tenant_1", serial="PRD-EMAIL-001",
            alert_type="unregistered_serial", severity="critical",
            risk_score=1.0, message="Unknown serial", details={},
            dedup_window_minutes=0,
        )
        delivered = []
        count = process_notification_batch(
            sender=lambda recipient, payload: delivered.append((recipient, payload)),
            batch_size=100,
        )
        assert count >= 1
        assert any(item[0] == "ops@example.com" and item[1]["alert_id"] == alert["id"] for item in delivered)
        rows = db.get_product_alert_notification_outbox("tenant_1", status="sent")
        delivered_row = next(item for item in rows if item["alert_id"] == alert["id"])
        attempts = db.get_product_alert_notification_attempts("tenant_1", delivered_row["id"])
        assert len(attempts) == 1
        assert attempts[0]["status"] == "sent"

    def test_notification_worker_retries_and_then_marks_terminal_failure(self):
        from notifications.worker import process_notification_batch

        db.update_product_alert_notification_settings(
            "tenant_1", True, "high", "ops@example.com"
        )
        alert = db.create_product_scan_alert(
            tenant_id="tenant_1", serial="PRD-EMAIL-002",
            alert_type="unregistered_serial", severity="critical",
            risk_score=1.0, message="Unknown serial", details={},
            dedup_window_minutes=0,
        )
        process_notification_batch(
            sender=lambda recipient, payload: (_ for _ in ()).throw(RuntimeError("SMTP unavailable")),
            batch_size=100,
        )
        rows = db.get_product_alert_notification_outbox("tenant_1")
        item = next(row for row in rows if row["alert_id"] == alert["id"])
        assert item["status"] == "pending"
        assert item["attempts"] == 1
        assert "SMTP unavailable" in item["last_error"]
        # Force the due time so the test can exhaust retries without sleeping.
        with db.get_conn() as conn:
            conn.execute(
                "UPDATE product_alert_notification_outbox SET next_attempt_at = NULL "
                "WHERE id = ?", (item["id"],)
            )
        for _ in range(4):
            process_notification_batch(
                sender=lambda recipient, payload: (_ for _ in ()).throw(RuntimeError("SMTP unavailable")),
                batch_size=100,
            )
            with db.get_conn() as conn:
                conn.execute(
                    "UPDATE product_alert_notification_outbox SET next_attempt_at = NULL "
                    "WHERE id = ?", (item["id"],)
                )
        final = next(row for row in db.get_product_alert_notification_outbox("tenant_1") if row["id"] == item["id"])
        assert final["status"] == "failed"
        assert final["attempts"] == 5
        attempts = db.get_product_alert_notification_attempts("tenant_1", item["id"])
        assert len(attempts) == 5
        assert attempts[-1]["status"] == "failed"

    def test_settings_api_accepts_email_recipient_and_keeps_tenant_scope(self):
        # Reset this tenant's state so the assertion is independent of test order.
        reset = client.patch(
            "/products/notification-settings",
            json={"enabled": True, "min_severity": "high", "email_recipient": None},
            headers=AUTH_2,
        )
        assert reset.status_code == 200
        response = client.patch(
            "/products/notification-settings",
            json={"enabled": True, "min_severity": "high", "email_recipient": "alerts@example.com"},
            headers=AUTH_1,
        )
        assert response.status_code == 200
        assert response.json()["email_recipient"] == "alerts@example.com"
        other = client.get("/products/notification-settings", headers=AUTH_2)
        assert other.json()["email_recipient"] is None

    def test_settings_api_rejects_invalid_email(self):
        response = client.patch(
            "/products/notification-settings",
            json={"enabled": True, "min_severity": "high", "email_recipient": "not-an-email"},
            headers=AUTH_1,
        )
        assert response.status_code == 422

    def test_attempt_history_endpoint_is_tenant_scoped(self):
        alert = db.create_product_scan_alert(
            tenant_id="tenant_1", serial="PRD-EMAIL-003",
            alert_type="unregistered_serial", severity="critical",
            risk_score=1.0, message="Unknown serial", details={},
            dedup_window_minutes=0,
        )
        notification = next(
            item for item in db.get_product_alert_notification_outbox("tenant_1")
            if item["alert_id"] == alert["id"]
        )
        own = client.get(
            f"/products/notifications/{notification['id']}/attempts", headers=AUTH_1
        )
        other = client.get(
            f"/products/notifications/{notification['id']}/attempts", headers=AUTH_2
        )
        assert own.status_code == 200
        assert other.status_code == 404


class TestAPIKeyHashing:
    def test_new_api_keys_are_hashed_at_rest_and_still_authenticate(self):
        from auth.security import validate_api_key

        raw_key = db.create_api_key("tenant_1")
        with db.get_conn() as conn:
            stored = conn.execute(
                "SELECT api_key FROM api_keys WHERE api_key = ?",
                (db._hash_api_key(raw_key),),
            ).fetchone()

        assert stored is not None
        assert stored["api_key"] != raw_key
        assert stored["api_key"].startswith("sha256$")
        authenticated = validate_api_key(raw_key)
        assert authenticated is not None
        assert authenticated["tenant_id"] == "tenant_1"

    def test_legacy_plaintext_api_key_is_migrated_on_first_use(self):
        from auth.security import validate_api_key

        legacy_key = "legacy-test-key-that-is-not-a-real-secret"
        with db.get_conn() as conn:
            conn.execute(
                "INSERT INTO api_keys (api_key, tenant_id, permissions, rate_limit, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (legacy_key, "tenant_1", "read,predict", 1000, "2026-12-12T00:00:00+00:00"),
            )

        authenticated = validate_api_key(legacy_key)
        assert authenticated is not None
        assert authenticated["tenant_id"] == "tenant_1"
        with db.get_conn() as conn:
            migrated = conn.execute(
                "SELECT api_key FROM api_keys WHERE api_key = ?",
                (db._hash_api_key(legacy_key),),
            ).fetchone()
            plaintext = conn.execute(
                "SELECT api_key FROM api_keys WHERE api_key = ?",
                (legacy_key,),
            ).fetchone()

        assert migrated is not None
        assert plaintext is None



def test_product_lookup_applies_tenant_predicate():
    serial = "PRD-TENANT-LOOKUP-REGRESSION"
    db.create_product(serial, "tenant_1", "Tenant One Product")

    assert db.get_product(serial, "tenant_1")["tenant_id"] == "tenant_1"
    assert db.get_product(serial, "tenant_2") is None



def test_product_database_read_requires_tenant_argument():
    import inspect

    assert inspect.signature(db.get_product).parameters["tenant_id"].default is inspect.Parameter.empty


def test_record_scan_rejects_product_owned_by_another_tenant():
    serial = "PRD-CROSS-TENANT-SCAN-REJECT"
    db.create_product(serial, "tenant_1", "Tenant One Product")

    import pytest
    with pytest.raises(ValueError, match="does not exist for this tenant"):
        db.record_scan(serial, "tenant_2", DELHI[0], DELHI[1])

    assert db.get_scan_history(serial, "tenant_1") == []
    assert db.get_scan_history(serial, "tenant_2") == []


def test_record_scan_rejects_invalid_coordinates_and_history_limits():
    serial = "PRD-INVALID-SCAN-INPUT"
    db.create_product(serial, "tenant_1", "Test Product")

    import pytest
    with pytest.raises(ValueError, match="coordinates"):
        db.record_scan(serial, "tenant_1", float("nan"), 10.0)
    with pytest.raises(ValueError, match="coordinates"):
        db.record_scan(serial, "tenant_1", True, 10.0)
    with pytest.raises(ValueError, match="limit"):
        db.get_scan_history(serial, "tenant_1", -1)
    with pytest.raises(ValueError, match="limit"):
        db.get_scan_history(serial, "tenant_1", 201)
