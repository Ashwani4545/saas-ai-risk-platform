"""Unit tests for read-only restored-database integrity checks."""
import pytest
from scripts import verify_restored_database as verifier


def test_migration_ledger_accepts_exact_supported_schema():
    verifier.validate_migration_ledger([
        {"version": 1, "name": "baseline_schema_and_legacy_column_upgrades"},
        {"version": 2, "name": "persistent_jwt_auth_sessions"},
        {"version": 3, "name": "tamper_evident_append_only_audit_events"},
    ])


@pytest.mark.parametrize("rows", [
    [{"version": 1, "name": "baseline_schema_and_legacy_column_upgrades"}],
    [
        {"version": 1, "name": "baseline_schema_and_legacy_column_upgrades"},
        {"version": 2, "name": "wrong"},
        {"version": 3, "name": "tamper_evident_append_only_audit_events"},
    ],
    [
        {"version": 1, "name": "baseline_schema_and_legacy_column_upgrades"},
        {"version": 2, "name": "persistent_jwt_auth_sessions"},
        {"version": 3, "name": "tamper_evident_append_only_audit_events"},
        {"version": 4, "name": "unknown"},
    ],
])
def test_migration_ledger_rejects_missing_unknown_or_mismatched_rows(rows):
    with pytest.raises(RuntimeError, match="migration ledger mismatch"):
        verifier.validate_migration_ledger(rows)


def test_required_schema_accepts_complete_database():
    verifier.validate_required_schema(
        verifier.REQUIRED_TABLES,
        verifier.REQUIRED_AUDIT_COLUMNS,
        {"security_audit_events_append_only"},
    )


def test_required_schema_rejects_missing_append_only_trigger():
    with pytest.raises(RuntimeError, match="append-only audit trigger"):
        verifier.validate_required_schema(
            verifier.REQUIRED_TABLES, verifier.REQUIRED_AUDIT_COLUMNS, set()
        )


def test_audit_verifier_checks_each_distinct_tenant_once():
    checked = []
    result = verifier.verify_tenant_audit_chains(
        ["tenant_b", "tenant_a", "tenant_b"],
        lambda tenant: checked.append(tenant) or {"valid": True, "checked_events": 2},
    )
    assert checked == ["tenant_a", "tenant_b"]
    assert result == {"tenants_checked": 2, "audit_events_checked": 4}


def test_audit_verifier_fails_on_corrupt_tenant_chain():
    with pytest.raises(RuntimeError, match="tenant 'tenant_b'.*event id: 17"):
        verifier.verify_tenant_audit_chains(
            ["tenant_a", "tenant_b"],
            lambda tenant: (
                {"valid": True, "checked_events": 1} if tenant == "tenant_a"
                else {"valid": False, "first_invalid_event_id": 17}
            ),
        )
