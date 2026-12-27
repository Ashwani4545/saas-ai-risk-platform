"""Versioned, transactional database schema migrations.

Migration 1 is an idempotent baseline for databases created before this
migration ledger existed. New schema changes must be added as later versions.
"""
from datetime import datetime, timezone

from core.audit import calculate_audit_event_hash


def _apply_baseline(conn, is_postgres, prepare_postgres_schema):
    schema_sql = """
            CREATE TABLE IF NOT EXISTS tenants (
                tenant_id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS users (
                username TEXT PRIMARY KEY,
                password_hash TEXT NOT NULL,
                tenant_id TEXT NOT NULL REFERENCES tenants(tenant_id),
                roles TEXT NOT NULL,
                is_active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS api_keys (
                api_key TEXT PRIMARY KEY,
                tenant_id TEXT NOT NULL REFERENCES tenants(tenant_id),
                permissions TEXT NOT NULL,
                rate_limit INTEGER NOT NULL DEFAULT 1000,
                created_at TEXT NOT NULL,
                revoked_at TEXT
            );

            CREATE TABLE IF NOT EXISTS api_key_usage_buckets (
                tenant_id TEXT NOT NULL,
                key_fingerprint TEXT NOT NULL,
                bucket_start TEXT NOT NULL,
                requests INTEGER NOT NULL DEFAULT 0,
                allowed_requests INTEGER NOT NULL DEFAULT 0,
                blocked_requests INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (tenant_id, key_fingerprint, bucket_start)
            );

            CREATE TABLE IF NOT EXISTS security_audit_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                tenant_id TEXT NOT NULL,
                actor TEXT NOT NULL,
                action TEXT NOT NULL,
                target_fingerprint TEXT,
                details_json TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_security_audit_tenant_created
                ON security_audit_events(tenant_id, created_at DESC);

            CREATE INDEX IF NOT EXISTS idx_api_key_usage_tenant_bucket
                ON api_key_usage_buckets(tenant_id, bucket_start);

            CREATE TABLE IF NOT EXISTS predictions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                tenant_id TEXT NOT NULL,
                customer_id INTEGER NOT NULL,
                model_version TEXT NOT NULL,
                risk_score REAL NOT NULL,
                risk_class INTEGER NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS products (
                serial TEXT PRIMARY KEY,
                tenant_id TEXT NOT NULL REFERENCES tenants(tenant_id),
                product_name TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS scan_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                serial TEXT NOT NULL,
                tenant_id TEXT NOT NULL,
                latitude REAL NOT NULL,
                longitude REAL NOT NULL,
                scanned_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS product_scan_alerts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                tenant_id TEXT NOT NULL,
                serial TEXT NOT NULL,
                alert_type TEXT NOT NULL,
                severity TEXT NOT NULL,
                risk_score REAL NOT NULL,
                message TEXT NOT NULL,
                details_json TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'open',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                occurrence_count INTEGER NOT NULL DEFAULT 1,
                last_seen_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS product_alert_notification_settings (
                tenant_id TEXT PRIMARY KEY,
                enabled INTEGER NOT NULL DEFAULT 1,
                min_severity TEXT NOT NULL DEFAULT 'high',
                email_recipient TEXT,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS product_alert_notification_outbox (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                tenant_id TEXT NOT NULL,
                alert_id INTEGER NOT NULL,
                severity TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                attempts INTEGER NOT NULL DEFAULT 0,
                next_attempt_at TEXT,
                last_error TEXT,
                sent_at TEXT,
                processing_started_at TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE(tenant_id, alert_id)
            );

            CREATE INDEX IF NOT EXISTS idx_alert_notification_outbox_tenant_status
                ON product_alert_notification_outbox(tenant_id, status, created_at);

            CREATE TABLE IF NOT EXISTS product_alert_notification_attempts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                notification_id INTEGER NOT NULL,
                tenant_id TEXT NOT NULL,
                attempt_number INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'processing',
                started_at TEXT NOT NULL,
                completed_at TEXT,
                error TEXT,
                UNIQUE(notification_id, attempt_number)
            );

            CREATE INDEX IF NOT EXISTS idx_alert_notification_attempts_tenant_notification
                ON product_alert_notification_attempts(tenant_id, notification_id, attempt_number);

            CREATE INDEX IF NOT EXISTS idx_product_alerts_tenant_status_created
                ON product_scan_alerts(tenant_id, status, created_at);
            CREATE INDEX IF NOT EXISTS idx_product_alerts_tenant_serial
                ON product_scan_alerts(tenant_id, serial);

            CREATE INDEX IF NOT EXISTS idx_scan_events_serial ON scan_events(serial);
            CREATE INDEX IF NOT EXISTS idx_scan_events_tenant_serial_scanned_at
                ON scan_events(tenant_id, serial, scanned_at);
            """
    if is_postgres:
        schema_sql = prepare_postgres_schema(schema_sql)

    # Execute statements individually so SQLite does not implicitly commit
    # the surrounding migration transaction (unlike sqlite3.executescript).
    for statement in schema_sql.split(";"):
        statement = statement.strip()
        if statement:
            conn.execute(statement)

    def columns(table_name):
        if is_postgres:
            rows = conn.execute(
                "SELECT column_name AS name FROM information_schema.columns "
                "WHERE table_schema = current_schema() AND table_name = ?",
                (table_name,),
            ).fetchall()
        else:
            rows = conn.execute(f"PRAGMA table_info({table_name})").fetchall()
        return {row["name"] for row in rows}

    api_key_columns = columns("api_keys")
    if "revoked_at" not in api_key_columns:
        conn.execute("ALTER TABLE api_keys ADD COLUMN revoked_at TEXT")

    alert_columns = columns("product_scan_alerts")
    if "occurrence_count" not in alert_columns:
        conn.execute(
            "ALTER TABLE product_scan_alerts "
            "ADD COLUMN occurrence_count INTEGER NOT NULL DEFAULT 1"
        )
    if "last_seen_at" not in alert_columns:
        conn.execute("ALTER TABLE product_scan_alerts ADD COLUMN last_seen_at TEXT")
        conn.execute(
            "UPDATE product_scan_alerts SET last_seen_at = updated_at "
            "WHERE last_seen_at IS NULL"
        )

    settings_columns = columns("product_alert_notification_settings")
    if "email_recipient" not in settings_columns:
        conn.execute(
            "ALTER TABLE product_alert_notification_settings ADD COLUMN email_recipient TEXT"
        )

    outbox_columns = columns("product_alert_notification_outbox")
    for column, definition in {
        "next_attempt_at": "TEXT",
        "last_error": "TEXT",
        "sent_at": "TEXT",
        "processing_started_at": "TEXT",
    }.items():
        if column not in outbox_columns:
            conn.execute(
                "ALTER TABLE product_alert_notification_outbox "
                f"ADD COLUMN {column} {definition}"
            )


def _apply_auth_sessions(conn, is_postgres, prepare_postgres_schema):
    """Persist JWT session identifiers so issued access tokens can be revoked."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS auth_sessions (
            jti TEXT PRIMARY KEY,
            username TEXT NOT NULL,
            tenant_id TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            created_at TEXT NOT NULL,
            revoked_at TEXT
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_auth_sessions_tenant_user "
        "ON auth_sessions(tenant_id, username, expires_at)"
    )


def _apply_audit_event_integrity(conn, is_postgres, prepare_postgres_schema):
    """Backfill a per-tenant hash chain and make audit rows append-only."""
    if is_postgres:
        conn.execute("ALTER TABLE security_audit_events ADD COLUMN previous_hash TEXT")
        conn.execute("ALTER TABLE security_audit_events ADD COLUMN event_hash TEXT")
    else:
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(security_audit_events)").fetchall()}
        if "previous_hash" not in columns:
            conn.execute("ALTER TABLE security_audit_events ADD COLUMN previous_hash TEXT")
        if "event_hash" not in columns:
            conn.execute("ALTER TABLE security_audit_events ADD COLUMN event_hash TEXT")

    rows = conn.execute(
        """SELECT id, tenant_id, actor, action, target_fingerprint, details_json, created_at
           FROM security_audit_events ORDER BY tenant_id ASC, id ASC"""
    ).fetchall()
    previous_by_tenant = {}
    for row in rows:
        item = dict(row)
        previous_hash = previous_by_tenant.get(item["tenant_id"])
        event_hash = calculate_audit_event_hash(
            item["tenant_id"], item["actor"], item["action"], item["target_fingerprint"],
            item["details_json"], item["created_at"], previous_hash,
        )
        conn.execute(
            "UPDATE security_audit_events SET previous_hash = ?, event_hash = ? WHERE id = ?",
            (previous_hash, event_hash, item["id"]),
        )
        previous_by_tenant[item["tenant_id"]] = event_hash

    if is_postgres:
        conn.execute(
            """CREATE OR REPLACE FUNCTION reject_security_audit_event_mutation()
               RETURNS trigger LANGUAGE plpgsql AS $audit$
               BEGIN
                   RAISE EXCEPTION 'security audit events are append-only';
               END;
               $audit$"""
        )
        conn.execute("DROP TRIGGER IF EXISTS security_audit_events_append_only ON security_audit_events")
        conn.execute(
            """CREATE TRIGGER security_audit_events_append_only
               BEFORE UPDATE OR DELETE ON security_audit_events
               FOR EACH ROW EXECUTE FUNCTION reject_security_audit_event_mutation()"""
        )
    else:
        conn.execute(
            """CREATE TRIGGER IF NOT EXISTS security_audit_events_no_update
               BEFORE UPDATE ON security_audit_events
               BEGIN SELECT RAISE(ABORT, 'security audit events are append-only'); END"""
        )
        conn.execute(
            """CREATE TRIGGER IF NOT EXISTS security_audit_events_no_delete
               BEFORE DELETE ON security_audit_events
               BEGIN SELECT RAISE(ABORT, 'security audit events are append-only'); END"""
        )


def _apply_api_key_expiration(conn, is_postgres, prepare_postgres_schema):
    """Add optional UTC expiration timestamps to API keys."""
    if is_postgres:
        conn.execute("ALTER TABLE api_keys ADD COLUMN IF NOT EXISTS expires_at TEXT")
    else:
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(api_keys)").fetchall()}
        if "expires_at" not in columns:
            conn.execute("ALTER TABLE api_keys ADD COLUMN expires_at TEXT")


def _apply_api_key_anomaly_alerts(conn, is_postgres, prepare_postgres_schema):
    """Persist deduplicated tenant-scoped API-key anomaly alerts."""
    conn.execute(
        """CREATE TABLE IF NOT EXISTS api_key_anomaly_alerts (
            alert_id TEXT PRIMARY KEY,
            tenant_id TEXT NOT NULL,
            key_fingerprint TEXT NOT NULL,
            alert_type TEXT NOT NULL,
            severity TEXT NOT NULL,
            message TEXT NOT NULL,
            details_json TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'open',
            occurrence_count INTEGER NOT NULL DEFAULT 1,
            first_seen_at TEXT NOT NULL,
            last_seen_at TEXT NOT NULL,
            acknowledged_at TEXT
        )"""
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_api_key_anomaly_tenant_status "
        "ON api_key_anomaly_alerts(tenant_id, status, last_seen_at DESC)"
    )

def _apply_tenant_prediction_index(conn, is_postgres, prepare_postgres_schema):
    """Speed up tenant-scoped recent-prediction queries on both backends."""
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_predictions_tenant_id_desc "
        "ON predictions(tenant_id, id DESC)"
    )


def _apply_tenant_product_identity(conn, is_postgres, prepare_postgres_schema):
    """Allow identical product serials in separate tenants."""
    if is_postgres:
        conn.execute("ALTER TABLE products DROP CONSTRAINT IF EXISTS products_pkey")
        conn.execute(
            "ALTER TABLE products ADD CONSTRAINT products_pkey PRIMARY KEY (tenant_id, serial)"
        )
        return

    conn.execute(
        """
        CREATE TABLE products_tenant_key (
            serial TEXT NOT NULL,
            tenant_id TEXT NOT NULL REFERENCES tenants(tenant_id),
            product_name TEXT NOT NULL,
            created_at TEXT NOT NULL,
            PRIMARY KEY (tenant_id, serial)
        )
        """
    )
    conn.execute(
        "INSERT INTO products_tenant_key (serial, tenant_id, product_name, created_at) "
        "SELECT serial, tenant_id, product_name, created_at FROM products"
    )
    conn.execute("DROP TABLE products")
    conn.execute("ALTER TABLE products_tenant_key RENAME TO products")


def _apply_operational_query_indexes(conn, is_postgres, prepare_postgres_schema):
    """Index tenant product history and due notification-worker lookups."""
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_scan_events_tenant_serial_id_desc "
        "ON scan_events(tenant_id, serial, id DESC)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_notification_outbox_worker_due "
        "ON product_alert_notification_outbox(status, next_attempt_at, processing_started_at, created_at, id)"
    )


MIGRATIONS = [
    (1, "baseline_schema_and_legacy_column_upgrades", _apply_baseline),
    (2, "persistent_jwt_auth_sessions", _apply_auth_sessions),
    (3, "tamper_evident_append_only_audit_events", _apply_audit_event_integrity),
    (4, "api_key_expiration", _apply_api_key_expiration),
    (5, "persistent_api_key_anomaly_alerts", _apply_api_key_anomaly_alerts),
    (6, "tenant_scoped_prediction_history_index", _apply_tenant_prediction_index),
    (7, "tenant_scoped_product_identity", _apply_tenant_product_identity),
    (8, "operational_query_indexes", _apply_operational_query_indexes),
]


def run_migrations(conn, is_postgres=False, prepare_postgres_schema=lambda sql: sql):
    """Apply each unapplied migration exactly once, in ascending version order."""
    if is_postgres:
        conn.execute("SELECT pg_advisory_xact_lock(7349216501)")
    else:
        # Serialize startup migrations across SQLite processes.
        conn.execute("BEGIN IMMEDIATE")

    conn.execute(
        """CREATE TABLE IF NOT EXISTS schema_migrations (
            version INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            applied_at TEXT NOT NULL
        )"""
    )
    applied = {
        row["version"]
        for row in conn.execute("SELECT version FROM schema_migrations").fetchall()
    }
    known_versions = {version for version, _, _ in MIGRATIONS}
    unknown_versions = sorted(applied - known_versions)
    if unknown_versions:
        latest_supported = max(known_versions, default=0)
        raise RuntimeError(
            "Database schema was migrated by a newer or incompatible application "
            f"(unknown migration versions: {unknown_versions}; "
            f"latest supported version: {latest_supported}). "
            "Refusing to start without a compatible migration implementation."
        )

    for version, name, migration in MIGRATIONS:
        if version in applied:
            continue
        migration(conn, is_postgres, prepare_postgres_schema)
        conn.execute(
            "INSERT INTO schema_migrations (version, name, applied_at) VALUES (?, ?, ?)",
            (version, name, datetime.now(timezone.utc).isoformat()),
        )
