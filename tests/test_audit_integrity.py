"""Regression tests for append-only, tenant-scoped audit integrity."""
import uuid
import pytest
from core import db


def _tenant():
    return "audit_" + uuid.uuid4().hex[:20]


def test_audit_events_form_a_valid_per_tenant_hash_chain():
    tenant_id = _tenant()
    db.record_security_audit_event(tenant_id, "alice", "auth.login.success")
    db.record_security_audit_event(tenant_id, "alice", "api_key.created", details={"permissions": ["read"]})
    result = db.verify_security_audit_chain(tenant_id)
    events = db.get_security_audit_events(tenant_id)
    assert result["valid"] is True
    assert result["checked_events"] == 2
    assert result["first_invalid_event_id"] is None
    assert events[0]["event_hash"]
    assert events[0]["previous_hash"] == events[1]["event_hash"]


def test_audit_integrity_detects_modified_event_content():
    tenant_id = _tenant()
    db.record_security_audit_event(tenant_id, "alice", "auth.login.success")
    with db.get_conn() as conn:
        if db._is_postgres():
            conn.execute("ALTER TABLE security_audit_events DISABLE TRIGGER security_audit_events_append_only")
        else:
            conn.execute("DROP TRIGGER IF EXISTS security_audit_events_no_update")
        conn.execute("UPDATE security_audit_events SET action = ? WHERE tenant_id = ?", ("tampered", tenant_id))
        if db._is_postgres():
            conn.execute("ALTER TABLE security_audit_events ENABLE TRIGGER security_audit_events_append_only")
        else:
            conn.execute(
                """CREATE TRIGGER security_audit_events_no_update
                   BEFORE UPDATE ON security_audit_events
                   BEGIN SELECT RAISE(ABORT, 'security audit events are append-only'); END"""
            )
    result = db.verify_security_audit_chain(tenant_id)
    assert result["valid"] is False
    assert result["first_invalid_event_id"] is not None


def test_audit_events_reject_direct_update_and_delete():
    tenant_id = _tenant()
    db.record_security_audit_event(tenant_id, "alice", "auth.login.success")
    with pytest.raises(Exception, match="append-only"):
        with db.get_conn() as conn:
            conn.execute("UPDATE security_audit_events SET action = ? WHERE tenant_id = ?", ("tampered", tenant_id))
    with pytest.raises(Exception, match="append-only"):
        with db.get_conn() as conn:
            conn.execute("DELETE FROM security_audit_events WHERE tenant_id = ?", (tenant_id,))


def test_audit_integrity_is_tenant_scoped():
    tenant_a, tenant_b = _tenant(), _tenant()
    db.record_security_audit_event(tenant_a, "alice", "test.event")
    db.record_security_audit_event(tenant_b, "bob", "test.event")
    result = db.verify_security_audit_chain(tenant_a)
    assert result["valid"] is True
    assert result["checked_events"] == 1
