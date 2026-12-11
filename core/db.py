"""Persistent storage for users, API keys, tenants, predictions and product alerts.

SQLite is the zero-configuration local default. Set DATABASE_URL to use
PostgreSQL for shared transactional storage across multiple API/worker instances.
The domain layer keeps tenant predicates explicit on both backends.
"""
import hashlib
import json
import os
import secrets
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from core.config import DATABASE_PATH, DATABASE_URL, SEED_DEMO_DATA, PRODUCT_ALERT_DEDUP_WINDOW_MINUTES
from core.tenancy import validate_tenant_id

_lock = threading.Lock()


def _is_postgres() -> bool:
    return DATABASE_URL.startswith(("postgresql://", "postgres://"))


def _prepare_postgres_schema(schema_sql: str) -> str:
    """Convert SQLite identity columns to PostgreSQL identity sequences."""
    return schema_sql.replace("INTEGER PRIMARY KEY AUTOINCREMENT", "BIGSERIAL PRIMARY KEY")


def _prepare_postgres_sql(query: str) -> str:
    query = query.replace("?", "%s")
    query = query.replace("BEGIN IMMEDIATE", "BEGIN")
    query = query.replace("ADD COLUMN ", "ADD COLUMN IF NOT EXISTS ")
    query = query.replace("risk_score = MAX(risk_score, %s)", "risk_score = GREATEST(risk_score, %s)")
    return query


class _PostgresConnection:
    def __init__(self, connection, release=None):
        self._connection = connection
        self._release = release
        self._closed = False

    def execute(self, query, params=()):
        # psycopg starts a transaction on the first statement; SELECT 1 is the
        # PostgreSQL equivalent of SQLite's explicit BEGIN IMMEDIATE boundary.
        if query.strip().upper() == "BEGIN IMMEDIATE":
            query = "SELECT 1"
        return self._connection.execute(_prepare_postgres_sql(query), params)

    def executescript(self, script):
        for statement in script.split(";"):
            statement = statement.strip()
            if statement:
                self.execute(statement)

    def commit(self):
        self._connection.commit()

    def close(self):
        if self._closed:
            return
        self._closed = True
        if self._release is not None:
            # psycopg_pool checks/reset connections (including rollback of any
            # open transaction) before making them available to another caller.
            self._release(self._connection)
        else:
            self._connection.close()


_pool_lock = threading.Lock()
_postgres_pool = None


def _get_postgres_pool():
    """Return the process-wide PostgreSQL pool, creating it on first use."""
    global _postgres_pool
    if _postgres_pool is None:
        with _pool_lock:
            if _postgres_pool is None:
                try:
                    from psycopg.rows import dict_row
                    from psycopg_pool import ConnectionPool
                except ImportError as exc:
                    raise RuntimeError(
                        "PostgreSQL DATABASE_URL requires psycopg[binary,pool]. "
                        "Install project requirements."
                    ) from exc

                min_size = int(os.getenv("POSTGRES_POOL_MIN_SIZE", "1"))
                max_size = int(os.getenv("POSTGRES_POOL_MAX_SIZE", "10"))
                timeout = float(os.getenv("POSTGRES_POOL_TIMEOUT_SECONDS", "5"))
                if min_size < 0 or max_size < 1 or min_size > max_size or timeout <= 0:
                    raise RuntimeError(
                        "Invalid PostgreSQL pool settings: require min_size >= 0, "
                        "max_size >= 1, min_size <= max_size, and timeout > 0."
                    )
                pool = ConnectionPool(
                    conninfo=DATABASE_URL,
                    min_size=min_size,
                    max_size=max_size,
                    timeout=timeout,
                    kwargs={"row_factory": dict_row, "connect_timeout": 5},
                    open=False,
                )
                pool.open(wait=True)
                _postgres_pool = pool
    return _postgres_pool


def _connect():
    if _is_postgres():
        pool = _get_postgres_pool()
        try:
            connection = pool.getconn()
        except Exception as exc:
            raise RuntimeError("Unable to acquire a PostgreSQL connection from the pool.") from exc
        return _PostgresConnection(connection, release=pool.putconn)
    os.makedirs(os.path.dirname(DATABASE_PATH) or ".", exist_ok=True)
    conn = sqlite3.connect(DATABASE_PATH, check_same_thread=False, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 30000")
    return conn


@contextmanager
def get_conn():
    if _is_postgres():
        conn = _connect()
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()
    else:
        with _lock:
            conn = _connect()
            try:
                yield conn
                conn.commit()
            finally:
                conn.close()


def init_db():
    """Create tables if they don't exist, and seed demo data once."""
    with get_conn() as conn:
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
        if _is_postgres():
            schema_sql = _prepare_postgres_schema(schema_sql)
        conn.executescript(schema_sql)

        def _columns(table_name):
            if _is_postgres():
                rows = conn.execute(
                    "SELECT column_name AS name FROM information_schema.columns "
                    "WHERE table_schema = current_schema() AND table_name = ?",
                    (table_name,),
                ).fetchall()
            else:
                rows = conn.execute(f"PRAGMA table_info({table_name})").fetchall()
            return {row["name"] for row in rows}

        api_key_columns = _columns("api_keys")
        if "revoked_at" not in api_key_columns:
            conn.execute("ALTER TABLE api_keys ADD COLUMN revoked_at TEXT")

        alert_columns = _columns("product_scan_alerts")
        if "occurrence_count" not in alert_columns:
            conn.execute(
                "ALTER TABLE product_scan_alerts "
                "ADD COLUMN occurrence_count INTEGER NOT NULL DEFAULT 1"
            )
        if "last_seen_at" not in alert_columns:
            conn.execute(
                "ALTER TABLE product_scan_alerts ADD COLUMN last_seen_at TEXT"
            )
            conn.execute(
                "UPDATE product_scan_alerts SET last_seen_at = updated_at "
                "WHERE last_seen_at IS NULL"
            )

        settings_columns = _columns("product_alert_notification_settings")
        if "email_recipient" not in settings_columns:
            conn.execute(
                "ALTER TABLE product_alert_notification_settings ADD COLUMN email_recipient TEXT"
            )

        outbox_columns = _columns("product_alert_notification_outbox")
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

    if SEED_DEMO_DATA:
        _seed_demo_data()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _hash_password(password: str) -> str:
    """Hash passwords with salted PBKDF2-HMAC-SHA256."""
    iterations = 600_000
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), bytes.fromhex(salt), iterations
    ).hex()
    return "pbkdf2_sha256$" + str(iterations) + "$" + salt + "$" + digest


def update_user_password_hash(username: str, password_hash: str) -> None:
    """Persist a newly generated password hash for a user."""
    with get_conn() as conn:
        conn.execute(
            "UPDATE users SET password_hash = ? WHERE username = ?",
            (password_hash, username),
        )


def _seed_demo_data():
    """Insert demo tenants/users/keys only if the DB is empty. Clearly demo-only
    credentials - never used as a real default in a deployed instance."""
    with get_conn() as conn:
        existing = conn.execute("SELECT COUNT(*) AS c FROM tenants").fetchone()["c"]
        if existing > 0:
            # Keep the built-in local demo key aligned with the product demo UI.
            # This only runs when SEED_DEMO_DATA is enabled; revoked keys stay revoked.
            conn.execute(
                "UPDATE api_keys SET permissions = ? "
                "WHERE tenant_id = ? AND api_key IN (?, ?) AND revoked_at IS NULL",
                (
                    "read,predict,write", "tenant_1",
                    _hash_api_key("demo-api-key-tenant1"), "demo-api-key-tenant1",
                ),
            )
            return

        for tenant_id, name in [("admin", "Admin"), ("tenant_1", "Demo Tenant 1"), ("tenant_2", "Demo Tenant 2")]:
            conn.execute(
                "INSERT INTO tenants (tenant_id, name, created_at) VALUES (?, ?, ?) ON CONFLICT DO NOTHING",
                (tenant_id, name, _now()),
            )

        conn.execute(
            "INSERT INTO users (username, password_hash, tenant_id, roles, is_active, created_at) "
            "VALUES (?, ?, ?, ?, 1, ?) ON CONFLICT DO NOTHING",
            ("admin", _hash_password("admin123"), "admin", "admin,user", _now()),
        )
        conn.execute(
            "INSERT INTO users (username, password_hash, tenant_id, roles, is_active, created_at) "
            "VALUES (?, ?, ?, ?, 1, ?) ON CONFLICT DO NOTHING",            ("user1", _hash_password("user123"), "tenant_1", "user", _now()),
        )

        conn.execute(
            "INSERT INTO api_keys (api_key, tenant_id, permissions, rate_limit, created_at) "
            "VALUES (?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
            (_hash_api_key("demo-api-key-tenant1"), "tenant_1", "read,predict,write", 1000, _now()),
        )
        conn.execute(
            "INSERT INTO api_keys (api_key, tenant_id, permissions, rate_limit, created_at) "
            "VALUES (?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
            (_hash_api_key("demo-api-key-tenant2"), "tenant_2", "read,predict,admin", 5000, _now()),
        )


# --- Users -----------------------------------------------------------------

def get_user(username: str) -> Optional[Dict[str, Any]]:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
        return dict(row) if row else None


def verify_password(plain_password: str, password_hash: str) -> bool:
    """Verify PBKDF2 hashes and legacy SHA-256 hashes during migration."""
    if password_hash.startswith("pbkdf2_sha256$"):
        try:
            scheme, iterations_text, salt, expected = password_hash.split("$", 3)
            iterations = int(iterations_text)
            if scheme != "pbkdf2_sha256" or not 100_000 <= iterations <= 2_000_000:
                return False
            actual = hashlib.pbkdf2_hmac(
                "sha256", plain_password.encode("utf-8"), bytes.fromhex(salt), iterations
            ).hex()
            return secrets.compare_digest(actual, expected)
        except (ValueError, TypeError):
            return False

    # Existing accounts are upgraded on their next successful login.
    if len(password_hash) == 64:
        legacy = hashlib.sha256(plain_password.encode("utf-8")).hexdigest()
        return secrets.compare_digest(legacy, password_hash)
    return False


def create_user(username: str, password: str, tenant_id: str, roles: List[str]) -> Dict[str, Any]:
    tenant_id = validate_tenant_id(tenant_id)
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO tenants (tenant_id, name, created_at) VALUES (?, ?, ?) "
            "ON CONFLICT(tenant_id) DO NOTHING",
            (tenant_id, tenant_id, _now()),
        )
        conn.execute(
            "INSERT INTO users (username, password_hash, tenant_id, roles, is_active, created_at) "
            "VALUES (?, ?, ?, ?, 1, ?)",
            (username, _hash_password(password), tenant_id, ",".join(roles), _now()),
        )
    return get_user(username)


# --- API keys ----------------------------------------------------------------

def _hash_api_key(api_key: str) -> str:
    """Return a deterministic SHA-256 lookup digest for a high-entropy API key.

    API keys are generated from 256 bits of randomness, so a fast one-way hash
    is appropriate here (unlike user passwords, which need a slow password KDF).
    """
    return "sha256$" + hashlib.sha256(api_key.encode("utf-8")).hexdigest()


def get_api_key(api_key: str) -> Optional[Dict[str, Any]]:
    """Look up a key by digest and transparently migrate legacy plaintext rows."""
    digest = _hash_api_key(api_key)
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM api_keys WHERE api_key = ? AND revoked_at IS NULL", (digest,)
        ).fetchone()
        if row is None:
            # Backward-compatible one-time migration for keys created before
            # hashed-at-rest storage was introduced.
            legacy = conn.execute(
                "SELECT * FROM api_keys WHERE api_key = ? AND revoked_at IS NULL", (api_key,)
            ).fetchone()
            if legacy is None:
                return None
            conn.execute(
                "UPDATE api_keys SET api_key = ? WHERE api_key = ?",
                (digest, api_key),
            )
            row = conn.execute(
                "SELECT * FROM api_keys WHERE api_key = ? AND revoked_at IS NULL", (digest,)
            ).fetchone()
        return dict(row) if row else None


def _api_key_fingerprint(api_key_hash: str) -> str:
    """Return a short, non-secret identifier derived from the stored digest."""
    return api_key_hash.split("$", 1)[-1][:16]


def create_api_key(tenant_id: str, permissions: Optional[List[str]] = None, rate_limit: int = 1000) -> str:
    """Create a random API key and persist only its one-way lookup digest."""
    if not 1 <= rate_limit <= 100000:
        raise ValueError("rate_limit must be between 1 and 100000")
    api_key = f"rsk_{secrets.token_urlsafe(32)}"
    perms = permissions or ["read", "predict"]
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO api_keys (api_key, tenant_id, permissions, rate_limit, created_at, revoked_at) "
            "VALUES (?, ?, ?, ?, ?, NULL)",
            (_hash_api_key(api_key), tenant_id, ",".join(perms), rate_limit, _now()),
        )
    return api_key


def list_api_keys(tenant_id: str) -> List[Dict[str, Any]]:
    """List metadata only for one tenant; never expose stored key digests."""
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT api_key, permissions, rate_limit, created_at, revoked_at "
            "FROM api_keys WHERE tenant_id = ? ORDER BY created_at DESC",
            (tenant_id,),
        ).fetchall()
        result = []
        for row in rows:
            stored_key = row["api_key"]
            if not stored_key.startswith("sha256$"):
                # Migrate legacy plaintext rows before deriving a public fingerprint.
                digest = _hash_api_key(stored_key)
                conn.execute(
                    "UPDATE api_keys SET api_key = ? WHERE api_key = ?",
                    (digest, stored_key),
                )
                stored_key = digest
            result.append({
                "fingerprint": _api_key_fingerprint(stored_key),
                "permissions": row["permissions"].split(",") if row["permissions"] else [],
                "rate_limit_per_minute": row["rate_limit"],
                "created_at": row["created_at"],
                "revoked_at": row["revoked_at"],
                "status": "revoked" if row["revoked_at"] else "active",
            })
    return result


def update_api_key_rate_limit(tenant_id: str, fingerprint: str, rate_limit: int) -> bool:
    """Update a key's quota only when its fingerprint and tenant both match."""
    import re
    if not re.fullmatch(r"[0-9a-f]{16}", fingerprint or "") or not 1 <= rate_limit <= 100000:
        return False
    with get_conn() as conn:
        result = conn.execute(
            "UPDATE api_keys SET rate_limit = ? "
            "WHERE tenant_id = ? AND substr(api_key, 8, 16) = ? AND revoked_at IS NULL",
            (rate_limit, tenant_id, fingerprint),
        )
        return result.rowcount == 1


def revoke_api_key(tenant_id: str, fingerprint: str) -> bool:
    """Revoke one active key belonging to the tenant."""
    import re
    if not re.fullmatch(r"[0-9a-f]{16}", fingerprint or ""):
        return False
    with get_conn() as conn:
        result = conn.execute(
            "UPDATE api_keys SET revoked_at = ? "
            "WHERE tenant_id = ? AND substr(api_key, 8, 16) = ? AND revoked_at IS NULL",
            (_now(), tenant_id, fingerprint),
        )
        return result.rowcount == 1


def rotate_api_key(tenant_id: str, fingerprint: str) -> Optional[str]:
    """Atomically revoke a key and issue a replacement with identical permissions/quota."""
    import re
    if not re.fullmatch(r"[0-9a-f]{16}", fingerprint or ""):
        return None    replacement = f"rsk_{secrets.token_urlsafe(32)}"
    with get_conn() as conn:
        old = conn.execute(
            "SELECT permissions, rate_limit FROM api_keys "
            "WHERE tenant_id = ? AND substr(api_key, 8, 16) = ? AND revoked_at IS NULL",
            (tenant_id, fingerprint),
        ).fetchone()
        if old is None:
            return None
        conn.execute(
            "UPDATE api_keys SET revoked_at = ? "
            "WHERE tenant_id = ? AND substr(api_key, 8, 16) = ? AND revoked_at IS NULL",
            (_now(), tenant_id, fingerprint),
        )
        conn.execute(
            "INSERT INTO api_keys (api_key, tenant_id, permissions, rate_limit, created_at, revoked_at) "
            "VALUES (?, ?, ?, ?, ?, NULL)",
            (_hash_api_key(replacement), tenant_id, old["permissions"], old["rate_limit"], _now()),
        )
    return replacement


# --- Predictions audit log ---------------------------------------------------

def record_prediction(tenant_id: str, customer_id: int, model_version: str, risk_score: float, risk_class: int):
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO predictions (tenant_id, customer_id, model_version, risk_score, risk_class, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (tenant_id, customer_id, model_version, risk_score, risk_class, _now()),
        )


def get_predictions_for_tenant(tenant_id: str, limit: int = 100) -> List[Dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM predictions WHERE tenant_id = ? ORDER BY id DESC LIMIT ?",
            (tenant_id, limit),
        ).fetchall()
        return [dict(r) for r in rows]


def get_scan_analytics(tenant_id: str, window_hours: int = 24, limit: int = 20) -> Dict[str, Any]:
    """Aggregate scan activity without ever crossing the tenant boundary.

    Locations are rounded to four decimal places before counting so tiny GPS
    jitter does not inflate the distinct-location metric.
    """
    if not 1 <= window_hours <= 720:
        raise ValueError("window_hours must be between 1 and 720")
    if not 1 <= limit <= 100:
        raise ValueError("limit must be between 1 and 100")

    cutoff = (datetime.now(timezone.utc) - timedelta(hours=window_hours)).isoformat()
    with get_conn() as conn:
        summary = conn.execute(
            """
            SELECT
                COUNT(*) AS total_scans,
                COUNT(DISTINCT serial) AS unique_products,
                COUNT(DISTINCT CASE WHEN serial IN (
                    SELECT serial FROM scan_events
                    WHERE tenant_id = ? AND scanned_at >= ?
                    GROUP BY serial HAVING COUNT(*) >= 2
                ) THEN serial END) AS repeated_products,
                COUNT(DISTINCT printf('%.4f,%.4f', latitude, longitude)) AS unique_locations
            FROM scan_events
            WHERE tenant_id = ? AND scanned_at >= ?
            """,
            (tenant_id, cutoff, tenant_id, cutoff),
        ).fetchone()
        repeated = conn.execute(
            """
            SELECT
                s.serial,
                COALESCE(p.product_name, 'Unknown product') AS product_name,
                COUNT(*) AS scan_count,
                COUNT(DISTINCT printf('%.4f,%.4f', s.latitude, s.longitude)) AS unique_locations,
                MAX(s.scanned_at) AS latest_scan_at
            FROM scan_events AS s
            LEFT JOIN products AS p
                ON p.serial = s.serial AND p.tenant_id = s.tenant_id
            WHERE s.tenant_id = ? AND s.scanned_at >= ?
            GROUP BY s.serial, p.product_name
            HAVING COUNT(*) >= 2
            ORDER BY scan_count DESC, latest_scan_at DESC
            LIMIT ?
            """,
            (tenant_id, cutoff, limit),
        ).fetchall()

    return {
        "tenant_id": tenant_id,
        "window_hours": window_hours,
        "summary": dict(summary),
        "repeated_products": [dict(row) for row in repeated],
    }


# --- Persistent product fraud alerts ----------------------------------------

def create_product_scan_alert(
    tenant_id: str,
    serial: str,
    alert_type: str,
    severity: str,
    risk_score: float,
    message: str,
    details: Dict[str, Any],
    dedup_window_minutes: int = PRODUCT_ALERT_DEDUP_WINDOW_MINUTES,
) -> Dict[str, Any]:
    """Create an alert or update a matching active alert within the dedup window."""
    if severity not in {"high", "critical"}:
        raise ValueError("severity must be high or critical")
    if not 0 <= dedup_window_minutes <= 1440:
        raise ValueError("dedup_window_minutes must be between 0 and 1440")
    now = _now()
    cutoff = (
        datetime.now(timezone.utc) - timedelta(minutes=dedup_window_minutes)
    ).isoformat()
    with get_conn() as conn:
        existing = None
        if dedup_window_minutes:
            existing = conn.execute(
                """
                SELECT * FROM product_scan_alerts
                WHERE tenant_id = ? AND serial = ? AND alert_type = ?
                  AND status IN ('open', 'acknowledged')
                  AND last_seen_at >= ?
                ORDER BY last_seen_at DESC, id DESC LIMIT 1
                """,
                (tenant_id, serial, alert_type, cutoff),
            ).fetchone()

        if existing:
            conn.execute(
                """
                UPDATE product_scan_alerts
                SET occurrence_count = occurrence_count + 1,
                    risk_score = MAX(risk_score, ?),
                    severity = CASE
                        WHEN severity = 'critical' OR ? = 'critical' THEN 'critical'
                        ELSE 'high'
                    END,
                    details_json = ?, updated_at = ?, last_seen_at = ?
                WHERE id = ? AND tenant_id = ?
                """,
                (
                    float(risk_score), severity, json.dumps(details, sort_keys=True),
                    now, now, existing["id"], tenant_id,
                ),
            )
            row = conn.execute(
                "SELECT * FROM product_scan_alerts WHERE id = ? AND tenant_id = ?",
                (existing["id"], tenant_id),
            ).fetchone()
            result = dict(row)
            result["deduplicated"] = True
        else:
            cursor = conn.execute(
                """
                INSERT INTO product_scan_alerts
                    (tenant_id, serial, alert_type, severity, risk_score, message,
                     details_json, status, created_at, updated_at,
                     occurrence_count, last_seen_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'open', ?, ?, 1, ?)
                RETURNING id
                """,
                (
                    tenant_id, serial, alert_type, severity, float(risk_score),
                    message, json.dumps(details, sort_keys=True), now, now, now,
                ),
            )
            row = conn.execute(
                "SELECT * FROM product_scan_alerts WHERE id = ? AND tenant_id = ?",
                (cursor.fetchone()["id"], tenant_id),
            ).fetchone()
            result = dict(row)
            result["deduplicated"] = False
    result["details"] = json.loads(result.pop("details_json"))
    _upsert_alert_notification(tenant_id, result)
    return result


def _upsert_alert_notification(tenant_id: str, alert: Dict[str, Any]) -> None:
    """Persist one tenant-scoped pending notification per alert; no network I/O."""
    with get_conn() as conn:
        settings = conn.execute(
            "SELECT enabled, min_severity FROM product_alert_notification_settings WHERE tenant_id = ?",
            (tenant_id,),
        ).fetchone()
        enabled = bool(settings["enabled"]) if settings else True
        minimum = settings["min_severity"] if settings else "high"
        severity_rank = {"high": 1, "critical": 2}
        if not enabled or severity_rank.get(alert["severity"], 0) < severity_rank[minimum]:
            return
        payload = {
            "event": "product.fraud_alert", "alert_id": alert["id"],
            "serial": alert["serial"], "alert_type": alert["alert_type"],
            "severity": alert["severity"], "risk_score": alert["risk_score"],
            "message": alert["message"],
            "occurrence_count": alert.get("occurrence_count", 1),
            "last_seen_at": alert.get("last_seen_at", alert["updated_at"]),
            "details": alert.get("details", {}),
        }
        now = _now()
        conn.execute(
            """
            INSERT INTO product_alert_notification_outbox
                (tenant_id, alert_id, severity, payload_json, status, attempts, created_at, updated_at)
            VALUES (?, ?, ?, ?, 'pending', 0, ?, ?)
            ON CONFLICT(tenant_id, alert_id) DO UPDATE SET
                severity = excluded.severity,
                payload_json = excluded.payload_json,
                updated_at = excluded.updated_at
            WHERE product_alert_notification_outbox.status = 'pending'
            """,
            (tenant_id, alert["id"], alert["severity"], json.dumps(payload, sort_keys=True), now, now),
        )
