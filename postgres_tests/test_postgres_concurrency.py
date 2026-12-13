"""PostgreSQL pool concurrency and tenant-isolation integration tests."""

import os
import sys
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import db


pytestmark = pytest.mark.skipif(
    not db._is_postgres(), reason="concurrent pooled writes require PostgreSQL"
)


def test_concurrent_prediction_writes_remain_tenant_isolated():
    """Parallel pooled connections must not mix tenant prediction records."""
    db.init_db()
    suffix = uuid4().hex[:12]
    tenant_a = f"load_a_{suffix}"
    tenant_b = f"load_b_{suffix}"

    # create_user provisions each tenant and gives the integration test unique
    # identities, avoiding assumptions about pre-seeded demo tenants.
    db.create_user(f"user_a_{suffix}", "test-password-a", tenant_a, ["user"])
    db.create_user(f"user_b_{suffix}", "test-password-b", tenant_b, ["user"])

    records_per_tenant = 24
    work = [
        (tenant_a, index, 0.1 + index / 100, 0)
        for index in range(records_per_tenant)
    ] + [
        (tenant_b, index, 0.7 + index / 100, 1)
        for index in range(records_per_tenant)
    ]

    def write_prediction(record):
        tenant_id, index, score, risk_class = record
        db.record_prediction(
            tenant_id=tenant_id,
            customer_id=10_000 + index,
            model_version="concurrency-test",
            risk_score=score,
            risk_class=risk_class,
        )

    with ThreadPoolExecutor(max_workers=8) as executor:
        list(executor.map(write_prediction, work))

    predictions_a = [
        row for row in db.get_predictions_for_tenant(tenant_a, limit=100)
        if row["model_version"] == "concurrency-test"
    ]
    predictions_b = [
        row for row in db.get_predictions_for_tenant(tenant_b, limit=100)
        if row["model_version"] == "concurrency-test"
    ]

    assert len(predictions_a) == records_per_tenant
    assert len(predictions_b) == records_per_tenant
    assert {row["risk_class"] for row in predictions_a} == {0}
    assert {row["risk_class"] for row in predictions_b} == {1}
    assert all(row["tenant_id"] == tenant_a for row in predictions_a)
    assert all(row["tenant_id"] == tenant_b for row in predictions_b)
