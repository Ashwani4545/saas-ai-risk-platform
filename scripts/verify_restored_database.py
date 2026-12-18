#!/usr/bin/env python3
"""Read-only application-level integrity checks for a restored PostgreSQL database."""
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from core import db

EXPECTED_MIGRATIONS = {
    1: "baseline_schema_and_legacy_column_upgrades",
    2: "persistent_jwt_auth_sessions",
    3: "tamper_evident_append_only_audit_events",
}
REQUIRED_TABLES = {
    "schema_migrations", "tenants", "users", "api_keys", "api_key_usage_buckets",
    "predictions", "products", "scan_events", "product_scan_alerts",
    "product_alert_notification_settings", "product_alert_notification_outbox",
    "product_alert_notification_attempts", "auth_sessions", "security_audit_events",
}
REQUIRED_AUDIT_COLUMNS = {
    "id", "tenant_id", "actor", "action", "target_fingerprint",
    "details_json", "created_at", "previous_hash", "event_hash",
}
TENANT_SCOPED_TABLES = (
    "users", "api_keys", "api_key_usage_buckets", "predictions", "products",
    "scan_events", "product_scan_alerts", "product_alert_notification_settings",
    "product_alert_notification_outbox", "product_alert_notification_attempts",
    "auth_sessions", "security_audit_events",
)


def validate_migration_ledger(rows):
    applied = {int(row["version"]): row["name"] for row in rows}
    if applied != EXPECTED_MIGRATIONS:
        missing = sorted(set(EXPECTED_MIGRATIONS) - set(applied))
        unexpected = sorted(set(applied) - set(EXPECTED_MIGRATIONS))
        mismatched = sorted(
            version for version in set(applied) & set(EXPECTED_MIGRATIONS)
            if applied[version] != EXPECTED_MIGRATIONS[version]
        )
        raise RuntimeError(
            "restored schema migration ledger mismatch "
            f"(missing={missing}, unexpected={unexpected}, mismatched={mismatched})"
        )


def validate_required_schema(actual_tables, audit_columns, enabled_audit_triggers):
    missing_tables = sorted(REQUIRED_TABLES - set(actual_tables))
    if missing_tables:
        raise RuntimeError(f"restored database is missing required tables: {missing_tables}")
    missing_columns = sorted(REQUIRED_AUDIT_COLUMNS - set(audit_columns))
    if missing_columns:
        raise RuntimeError(f"restored audit table is missing required columns: {missing_columns}")
    if "security_audit_events_append_only" not in set(enabled_audit_triggers):
        raise RuntimeError("restored database is missing its enabled append-only audit trigger")


def verify_tenant_audit_chains(tenant_ids, verifier):
    checked_tenants = checked_events = 0
    for tenant_id in sorted(set(tenant_ids)):
        result = verifier(tenant_id)
        if not result.get("valid"):
            raise RuntimeError(
                f"restored audit chain failed for tenant {tenant_id!r}; "
                f"first invalid event id: {result.get('first_invalid_event_id')}"
            )
        checked_tenants += 1
        checked_events += int(result.get("checked_events", 0))
    return {"tenants_checked": checked_tenants, "audit_events_checked": checked_events}


def verify_restored_database():
    if not db._is_postgres():
        raise RuntimeError("restore integrity verification requires PostgreSQL DATABASE_URL")
    with db.get_conn() as conn:
        migration_rows = conn.execute(
            "SELECT version, name FROM schema_migrations ORDER BY version"
        ).fetchall()
        table_rows = conn.execute(
            """SELECT table_name FROM information_schema.tables
               WHERE table_schema = current_schema() AND table_type = 'BASE TABLE'"""
        ).fetchall()
        audit_column_rows = conn.execute(
            """SELECT column_name FROM information_schema.columns
               WHERE table_schema = current_schema() AND table_name = 'security_audit_events'"""
        ).fetchall()
        trigger_rows = conn.execute(
            """SELECT tgname FROM pg_trigger
               WHERE tgrelid = 'security_audit_events'::regclass
                 AND NOT tgisinternal AND tgenabled IN ('O', 'A')"""
        ).fetchall()
        tenant_rows = conn.execute(
            """SELECT tenant_id FROM tenants
               UNION SELECT DISTINCT tenant_id FROM security_audit_events
               ORDER BY tenant_id"""
        ).fetchall()

        validate_migration_ledger(migration_rows)
        validate_required_schema(
            (r["table_name"] for r in table_rows),
            (r["column_name"] for r in audit_column_rows),
            (r["tgname"] for r in trigger_rows),
        )

        orphan_counts = {}
        for table_name in TENANT_SCOPED_TABLES:
            row = conn.execute(
                f"""SELECT COUNT(*) AS orphan_count FROM {table_name} AS child
                    LEFT JOIN tenants AS parent ON parent.tenant_id = child.tenant_id
                    WHERE parent.tenant_id IS NULL"""
            ).fetchone()
            count = int(row["orphan_count"])
            if count:
                orphan_counts[table_name] = count
        if orphan_counts:
            raise RuntimeError(
                f"restored database contains tenant references without a tenant row: {orphan_counts}"
            )
        tenant_ids = [r["tenant_id"] for r in tenant_rows]

    audit = verify_tenant_audit_chains(tenant_ids, db.verify_security_audit_chain)
    return {
        "status": "ok", "backend": "postgresql",
        "schema_migrations": len(EXPECTED_MIGRATIONS),
        "tenant_rows_checked": len(tenant_ids), **audit,
        "checks": [
            "migration ledger", "required application tables and audit columns",
            "enabled append-only audit trigger", "tenant reference consistency",
            "per-tenant audit hash-chain integrity",
        ],
    }


def main():
    try:
        result = verify_restored_database()
    except Exception as exc:
        print(f"RESTORE INTEGRITY VERIFICATION FAILED: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
