"""Tests for the versioned schema migration runner."""
import sqlite3

import pytest

from core.migrations import MIGRATIONS, run_migrations


def test_baseline_migration_creates_schema_and_records_version():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row

    run_migrations(conn)
    versions = conn.execute(
        "SELECT version, name FROM schema_migrations ORDER BY version"
    ).fetchall()

    assert [(row["version"], row["name"]) for row in versions] == [
        (version, name) for version, name, _ in MIGRATIONS
    ]
    assert conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='tenants'"
    ).fetchone() is not None
    assert conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='auth_sessions'"
    ).fetchone() is not None
    index = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='index' "
        "AND name='idx_predictions_tenant_id_desc'"
    ).fetchone()
    assert index is not None
    assert "tenant_id, id DESC" in index["sql"]
    scan_index = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='index' "
        "AND name='idx_scan_events_tenant_serial_id_desc'"
    ).fetchone()
    assert scan_index is not None
    assert "tenant_id, serial, id DESC" in scan_index["sql"]
    worker_index = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='index' "
        "AND name='idx_notification_outbox_worker_due'"
    ).fetchone()
    assert worker_index is not None
    assert "status, next_attempt_at, processing_started_at" in worker_index["sql"]


def test_migrations_are_idempotent():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row

    run_migrations(conn)
    conn.commit()
    run_migrations(conn)

    assert conn.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0] == len(MIGRATIONS)


def test_baseline_upgrades_legacy_sqlite_columns():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE tenants (tenant_id TEXT PRIMARY KEY, name TEXT NOT NULL, created_at TEXT NOT NULL)")
    conn.execute("CREATE TABLE api_keys (api_key TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, permissions TEXT NOT NULL, rate_limit INTEGER NOT NULL DEFAULT 1000, created_at TEXT NOT NULL)")
    conn.execute("CREATE TABLE product_scan_alerts (id INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id TEXT NOT NULL, serial TEXT NOT NULL, alert_type TEXT NOT NULL, severity TEXT NOT NULL, risk_score REAL NOT NULL, message TEXT NOT NULL, details_json TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'open', created_at TEXT NOT NULL, updated_at TEXT NOT NULL)")
    conn.execute("INSERT INTO product_scan_alerts (tenant_id, serial, alert_type, severity, risk_score, message, details_json, created_at, updated_at) VALUES ('t1', 's1', 'test', 'high', 0.8, 'legacy', '{}', 'created', 'updated')")
    conn.commit()

    run_migrations(conn)

    columns = {row["name"] for row in conn.execute("PRAGMA table_info(product_scan_alerts)")}
    row = conn.execute("SELECT occurrence_count, last_seen_at FROM product_scan_alerts").fetchone()
    assert {"occurrence_count", "last_seen_at"} <= columns
    assert row["occurrence_count"] == 1
    assert row["last_seen_at"] == "updated"


def test_refuses_database_with_unsupported_future_migration_version():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE schema_migrations ("
        "version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at TEXT NOT NULL)"
    )
    conn.execute(
        "INSERT INTO schema_migrations (version, name, applied_at) "
        "VALUES (99, 'future_schema_change', '2099-01-01T00:00:00+00:00')"
    )
    conn.commit()

    import pytest

    with pytest.raises(RuntimeError, match="newer or incompatible application"):
        run_migrations(conn)

    # The guard must fail before applying baseline DDL or changing the ledger.
    assert conn.execute(
        "SELECT COUNT(*) FROM schema_migrations WHERE version = 99"
    ).fetchone()[0] == 1
    assert conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='tenants'"
    ).fetchone() is None



def test_audit_integrity_migration_backfills_legacy_events_and_installs_guards():
    conn = sqlite3.connect(':memory:')
    conn.row_factory = sqlite3.Row
    from core.migrations import _apply_baseline, _apply_audit_event_integrity

    _apply_baseline(conn, False, lambda sql: sql)
    conn.execute(
        "INSERT INTO security_audit_events "
        "(tenant_id, actor, action, target_fingerprint, details_json, created_at) "
        "VALUES ('tenant_migrate', 'alice', 'legacy.event', NULL, '{}', '2026-01-01T00:00:00Z')"
    )
    _apply_audit_event_integrity(conn, False, lambda sql: sql)
    row = conn.execute(
        'SELECT previous_hash, event_hash FROM security_audit_events WHERE tenant_id = ?',
        ('tenant_migrate',),
    ).fetchone()
    assert row['previous_hash'] is None
    assert len(row['event_hash']) == 64
    with pytest.raises(sqlite3.IntegrityError, match='append-only'):
        conn.execute("UPDATE security_audit_events SET action = 'changed'")



def test_tenant_product_identity_migration_preserves_legacy_rows_and_foreign_keys():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute(
        "CREATE TABLE schema_migrations ("
        "version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at TEXT NOT NULL)"
    )

    # Build the schema exactly as it existed immediately before migration 7.
    for version, name, migration in MIGRATIONS:
        if version >= 7:
            break
        migration(conn, False, lambda sql: sql)
        conn.execute(
            "INSERT INTO schema_migrations (version, name, applied_at) VALUES (?, ?, ?)"
            if version > 1 else
            "INSERT INTO schema_migrations (version, name, applied_at) VALUES (?, ?, ?)",
            (version, name, "2026-12-01T00:00:00+00:00"),
        )

    conn.execute(
        "INSERT INTO tenants (tenant_id, name, created_at) VALUES (?, ?, ?)",
        ("tenant_legacy", "Legacy tenant", "2026-12-01"),
    )
    conn.execute(
        "INSERT INTO tenants (tenant_id, name, created_at) VALUES (?, ?, ?)",
        ("tenant_new", "New tenant", "2026-12-01"),
    )
    conn.execute(
        "INSERT INTO products (serial, tenant_id, product_name, created_at) "
        "VALUES (?, ?, ?, ?)",
        ("LEGACY-001", "tenant_legacy", "Legacy product", "2026-12-01"),
    )
    conn.commit()

    migration = next(item[2] for item in MIGRATIONS if item[0] == 7)
    migration(conn, False, lambda sql: sql)

    rows = conn.execute(
        "SELECT tenant_id, serial, product_name FROM products ORDER BY tenant_id"
    ).fetchall()
    assert [(row["tenant_id"], row["serial"], row["product_name"]) for row in rows] == [
        ("tenant_legacy", "LEGACY-001", "Legacy product")
    ]

    conn.execute(
        "INSERT INTO products (serial, tenant_id, product_name, created_at) "
        "VALUES (?, ?, ?, ?)",
        ("LEGACY-001", "tenant_new", "Same serial, new tenant", "2026-12-02"),
    )
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO products (serial, tenant_id, product_name, created_at) "
            "VALUES (?, ?, ?, ?)",
            ("LEGACY-001", "tenant_legacy", "Duplicate in tenant", "2026-12-02"),
        )

    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    conn.commit()
