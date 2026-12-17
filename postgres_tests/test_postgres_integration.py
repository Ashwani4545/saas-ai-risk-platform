"""Live PostgreSQL integration tests; skipped in the default SQLite CI matrix."""
import os
import sys
import uuid

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.config import DATABASE_URL

pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="DATABASE_URL is not configured")


@pytest.fixture(scope="module", autouse=True)
def _initialize_postgres_schema():
    from core import db

    db.init_db()


def test_postgres_tenant_scoped_audit_persistence():
    from core import db

    suffix = uuid.uuid4().hex[:10]
    tenant_id = f"pg_it_{suffix}"
    username = f"user_{suffix}"
    db.create_user(username, "test-only-password", tenant_id, ["admin"])
    db.record_security_audit_event(tenant_id, username, "integration.test")
    events = db.get_security_audit_events(tenant_id)

    assert len(events) == 1
    assert events[0]["tenant_id"] == tenant_id
    assert events[0]["actor"] == username
    integrity = db.verify_security_audit_chain(tenant_id)
    assert integrity["valid"] is True
    assert integrity["checked_events"] == 1
    assert db.get_security_audit_events("admin") == []


def test_postgres_notification_claim_and_lease_completion():
    from core import db

    suffix = uuid.uuid4().hex[:10]
    tenant_id = f"pg_it_{suffix}"
    serial = f"PG-ALERT-{suffix}"
    db.update_product_alert_notification_settings(
        tenant_id, True, "high", f"{tenant_id}@example.test"
    )
    first = db.create_product_scan_alert(
        tenant_id, serial, "integration_test", "high", 0.70,
        "PostgreSQL integration alert", {"source": "test"},
        dedup_window_minutes=0,
    )
    # Exercise PostgreSQL GREATEST() translation and deduplication update.
    updated = db.create_product_scan_alert(
        tenant_id, serial, "integration_test", "critical", 0.95,
        "Repeated PostgreSQL integration alert", {"source": "test"},
        dedup_window_minutes=60,
    )
    assert updated["id"] == first["id"]
    assert updated["risk_score"] == 0.95

    claimed = db.claim_pending_product_alert_notifications(limit=100)
    notification = next(
        item for item in claimed
        if item["tenant_id"] == tenant_id and item["payload"]["serial"] == serial
    )
    assert db.mark_product_alert_notification_sent(
        tenant_id, notification["id"], notification["attempts"]
    )
    outbox = db.get_product_alert_notification_outbox(tenant_id)
    assert next(item for item in outbox if item["id"] == notification["id"])["status"] == "sent"
