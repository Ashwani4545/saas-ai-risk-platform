"""PostgreSQL integration tests for competing notification workers."""

from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest

from core import db


pytestmark = pytest.mark.skipif(
    not db._is_postgres(),
    reason="notification claim race test requires PostgreSQL row-level locking",
)


def test_competing_workers_claim_each_notification_exactly_once():
    """Parallel workers must not receive overlapping live notification leases."""
    db.init_db()
    suffix = uuid4().hex[:12]
    tenant_id = f"claim_race_{suffix}"
    db.update_product_alert_notification_settings(
        tenant_id,
        enabled=True,
        min_severity="high",
        email_recipient=f"{tenant_id}@example.com",
    )

    notification_count = 24
    for index in range(notification_count):
        db.create_product_scan_alert(
            tenant_id=tenant_id,
            serial=f"CLAIM-{suffix}-{index}",
            alert_type="claim_race_test",
            severity="high",
            risk_score=0.9,
            message="Concurrent claim integration test",
            details={"test_run": suffix, "index": index},
            dedup_window_minutes=0,
        )

    def claim_batch(_):
        return db.claim_pending_product_alert_notifications(limit=6)

    with ThreadPoolExecutor(max_workers=4) as executor:
        batches = list(executor.map(claim_batch, range(4)))

    claimed = [item for batch in batches for item in batch]
    tenant_claims = [item for item in claimed if item["tenant_id"] == tenant_id]
    claimed_ids = [item["id"] for item in tenant_claims]

    assert len(tenant_claims) == notification_count
    assert len(set(claimed_ids)) == notification_count
    assert {item["attempts"] for item in tenant_claims} == {1}

    remaining = db.get_product_alert_notification_outbox(
        tenant_id, status="pending", limit=100
    )
    assert remaining == []
