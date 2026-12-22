"""Unit tests for read-only restored-database integrity checks."""
import pytest

from scripts import verify_restored_database as verifier


VALID_LEDGER = [
    {"version": version, "name": name}
    for version, name in verifier.EXPECTED_MIGRATIONS.items()
]


def test_migration_ledger_accepts_exact_supported_schema():
    verifier.validate_migration_ledger(VALID_LEDGER)


@pytest.mark.parametrize("rows", [
    VALID_LEDGER[:-1],
    [
        {**row, "name": "wrong"} if row["version"] == 2 else row
        for row in VALID_LEDGER
    ],
    VALID_LEDGER + [{"version": 99, "name": "unknown"}],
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
