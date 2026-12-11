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
