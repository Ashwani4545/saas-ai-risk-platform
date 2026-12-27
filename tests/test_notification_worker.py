"""Regression tests for tenant-bound notification worker lease updates."""

from core import db
from notifications.worker import process_notification_batch


def _claimed_notification(tenant_id="tenant_1"):
    db.update_product_alert_notification_settings(
        tenant_id, enabled=True, min_severity="high",
        email_recipient=f"{tenant_id}@example.com",
    )
    alert = db.create_product_scan_alert(
        tenant_id=tenant_id,
        serial=f"WORKER-{tenant_id}-001",
        alert_type="scan_anomaly",
        severity="high",
        risk_score=0.95,
        message="Test alert",
        details={"test": True},
        dedup_window_minutes=0,
    )
    claimed = db.claim_pending_product_alert_notifications(limit=100)
    return next(item for item in claimed if item["id"] == db.get_product_alert_notification_outbox(tenant_id)[0]["id"])


def test_notification_completion_requires_matching_tenant_and_lease():
    item = _claimed_notification("tenant_1")

    assert not db.mark_product_alert_notification_sent(
        "tenant_2", item["id"], item["attempts"]
    )
    assert not db.mark_product_alert_notification_sent(
        "tenant_1", item["id"], item["attempts"] + 1
    )
    assert db.mark_product_alert_notification_sent(
        "tenant_1", item["id"], item["attempts"]
    )

    outbox = db.get_product_alert_notification_outbox("tenant_1")
    event = next(row for row in outbox if row["id"] == item["id"])
    assert event["status"] == "sent"


def test_notification_failure_requires_matching_tenant_and_lease():
    item = _claimed_notification("tenant_2")

    assert not db.mark_product_alert_notification_failed(
        "tenant_1", item["id"], item["attempts"], "wrong tenant"
    )
    assert not db.mark_product_alert_notification_failed(
        "tenant_2", item["id"], item["attempts"] + 1, "stale lease"
    )
    assert db.mark_product_alert_notification_failed(
        "tenant_2", item["id"], item["attempts"], "temporary SMTP failure"
    )

    outbox = db.get_product_alert_notification_outbox("tenant_2")
    event = next(row for row in outbox if row["id"] == item["id"])
    assert event["status"] == "pending"
    assert event["last_error"] == "temporary SMTP failure"


def test_worker_passes_tenant_identity_when_finalizing(monkeypatch):
    calls = []
    claimed = [{
        "id": 99123,
        "tenant_id": "tenant_1",
        "attempts": 2,
        "email_recipient": "tenant_1@example.com",
        "payload": {"serial": "WORKER-TEST"},
    }]
    monkeypatch.setattr(db, "claim_pending_product_alert_notifications", lambda limit: claimed)
    monkeypatch.setattr(
        db, "mark_product_alert_notification_sent",
        lambda tenant_id, notification_id, attempts: calls.append(
            (tenant_id, notification_id, attempts)
        ) or True,
    )

    processed = process_notification_batch(sender=lambda recipient, payload: None)

    assert processed == 1
    assert calls == [("tenant_1", 99123, 2)]



def test_alert_and_notification_outbox_roll_back_together_when_enqueue_fails(monkeypatch):
    serial = "WORKER-ATOMIC-ROLLBACK-001"

    def fail_enqueue(conn, tenant_id, alert):
        raise RuntimeError("simulated outbox write failure")

    monkeypatch.setattr(db, "_upsert_alert_notification", fail_enqueue)

    import pytest
    with pytest.raises(RuntimeError, match="simulated outbox write failure"):
        db.create_product_scan_alert(
            tenant_id="tenant_1",
            serial=serial,
            alert_type="scan_anomaly",
            severity="high",
            risk_score=0.95,
            message="Atomicity regression test",
            details={"test": True},
            dedup_window_minutes=0,
        )

    with db.get_conn() as conn:
        alert_count = conn.execute(
            "SELECT COUNT(*) AS count FROM product_scan_alerts "
            "WHERE tenant_id = ? AND serial = ?",
            ("tenant_1", serial),
        ).fetchone()["count"]
        outbox_count = conn.execute(
            "SELECT COUNT(*) AS count FROM product_alert_notification_outbox "
            "WHERE tenant_id = ? AND alert_id IN ("
            "SELECT id FROM product_scan_alerts WHERE tenant_id = ? AND serial = ?)",
            ("tenant_1", "tenant_1", serial),
        ).fetchone()["count"]

    assert alert_count == 0
    assert outbox_count == 0



def test_alert_status_update_keeps_notification_outbox_atomic():
    alert = db.create_product_scan_alert(
        tenant_id="tenant_1",
        serial="WORKER-STATUS-UPDATE-001",
        alert_type="scan_anomaly",
        severity="high",
        risk_score=0.91,
        message="Status update test",
        details={"test": True},
        dedup_window_minutes=0,
    )

    updated = db.update_product_scan_alert_status(
        "tenant_1", alert["id"], "acknowledged"
    )

    assert updated is not None
    assert updated["status"] == "acknowledged"
    outbox = db.get_product_alert_notification_outbox("tenant_1")
    assert any(item["alert_id"] == alert["id"] for item in outbox)
