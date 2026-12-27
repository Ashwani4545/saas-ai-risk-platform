"""Persistent storage for users, API keys, tenants, predictions and product alerts.

SQLite is the zero-configuration local default. Set DATABASE_URL to use
PostgreSQL for shared transactional storage across multiple API/worker instances.
The domain layer keeps tenant predicates explicit on both backends.
"""
import hashlib
import json
import math
import os
import re
import secrets
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from core.config import DATABASE_PATH, DATABASE_URL, SEED_DEMO_DATA, PRODUCT_ALERT_DEDUP_WINDOW_MINUTES
from core.tenancy import validate_tenant_id
from core.audit import calculate_audit_event_hash

_lock = threading.Lock()


def _is_postgres() -> bool:
    return DATABASE_URL.startswith(("postgresql://", "postgres://"))


def _prepare_postgres_schema(schema_sql: str) -> str:
    """Convert SQLite identity columns to PostgreSQL identity sequences."""
    return schema_sql.replace("INTEGER PRIMARY KEY AUTOINCREMENT", "BIGSERIAL PRIMARY KEY")


def _prepare_postgres_sql(query: str) -> str:
    query = query.replace("?", "%s")
    query = query.replace("BEGIN IMMEDIATE", "BEGIN")
    query = re.sub(
        r"\bADD COLUMN\s+(?!IF\s+NOT\s+EXISTS\b)",
        "ADD COLUMN IF NOT EXISTS ",
        query,
        flags=re.IGNORECASE,
    )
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

    def rollback(self):
        self._connection.rollback()

    def close(self):
        if self._closed:
            return
        self._closed = True
        if self._release is not None:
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


def close_postgres_pool() -> None:
    """Close the process-wide PostgreSQL pool during application shutdown."""
    global _postgres_pool
    with _pool_lock:
        pool = _postgres_pool
        _postgres_pool = None
        if pool is not None:
            pool.close()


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
    """Commit successful units of work and explicitly roll back every failure."""
    if _is_postgres():
        conn = _connect()
        try:
            yield conn
            conn.commit()
        except BaseException:
            try:
                conn.rollback()
            finally:
                raise
        finally:
            conn.close()
    else:
        with _lock:
            conn = _connect()
            try:
                yield conn
                conn.commit()
            except BaseException:
                try:
                    conn.rollback()
                finally:
                    raise
            finally:
                conn.close()


def init_db():
    """Create tables if they don't exist, and seed demo data once."""
    with get_conn() as conn:
        from core.migrations import run_migrations

        run_migrations(conn, _is_postgres(), _prepare_postgres_schema)

    if SEED_DEMO_DATA:
        _seed_demo_data()


def get_connection_pool_stats() -> Dict[str, int]:
    """Return bounded, non-sensitive connection-pool statistics.

    SQLite has no shared connection pool, so its values are reported as zero.
    """
    if not _is_postgres():
        return {"size": 0, "available": 0, "waiting": 0, "max_size": 0}
    stats = _get_postgres_pool().get_stats()
    return {
        "size": int(stats.get("pool_size", 0)),
        "available": int(stats.get("pool_available", 0)),
        "waiting": int(stats.get("requests_waiting", 0)),
        "max_size": int(stats.get("pool_max", 0)),
    }


def check_database_health() -> Dict[str, Any]:
    """Run a bounded database connectivity check without exposing credentials."""
    backend = "postgresql" if _is_postgres() else "sqlite"
    try:
        with get_conn() as conn:
            row = conn.execute("SELECT 1 AS healthy").fetchone()
            if row is None or row["healthy"] != 1:
                raise RuntimeError("database health query returned an unexpected result")
        result: Dict[str, Any] = {"status": "ok", "backend": backend}
        if backend == "postgresql":
            # Pool statistics are operational metadata only; never expose DSNs.
            stats = _get_postgres_pool().get_stats()
            result["pool"] = {
                "size": stats.get("pool_size", 0),
                "available": stats.get("pool_available", 0),
                "waiting": stats.get("requests_waiting", 0),
            }
        return result
    except Exception:
        # Keep the response safe: driver errors may contain host or connection details.
        return {"status": "unavailable", "backend": backend}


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
            "VALUES (?, ?, ?, ?, 1, ?) ON CONFLICT DO NOTHING",
            ("user1", _hash_password("user123"), "tenant_1", "user", _now()),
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


def create_auth_session(
    jti: str, username: str, tenant_id: str, expires_at: str
) -> None:
    """Persist a JWT session before returning its bearer token to the client."""
    if not jti or len(jti) > 128 or not username or len(username) > 128:
        raise ValueError("A valid session identifier and username are required")
    tenant_id = validate_tenant_id(tenant_id)
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO auth_sessions
                (jti, username, tenant_id, expires_at, created_at, revoked_at)
            VALUES (?, ?, ?, ?, ?, NULL)
            """,
            (jti, username, tenant_id, expires_at, _now()),
        )


def is_auth_session_active(
    jti: str, username: str, tenant_id: str
) -> bool:
    """Return true only for a persisted, unrevoked, unexpired matching session."""
    tenant_id = validate_tenant_id(tenant_id)
    with get_conn() as conn:
        row = conn.execute(
            """
            SELECT 1 FROM auth_sessions
            WHERE jti = ? AND username = ? AND tenant_id = ?
              AND revoked_at IS NULL AND expires_at > ?
            """,
            (jti, username, tenant_id, _now()),
        ).fetchone()
    return row is not None


def revoke_auth_session(jti: str, username: str, tenant_id: str) -> bool:
    """Revoke only the caller's own active JWT session."""
    tenant_id = validate_tenant_id(tenant_id)
    with get_conn() as conn:
        cursor = conn.execute(
            """
            UPDATE auth_sessions SET revoked_at = ?
            WHERE jti = ? AND username = ? AND tenant_id = ?
              AND revoked_at IS NULL AND expires_at > ?
            """,
            (_now(), jti, username, tenant_id, _now()),
        )
    return cursor.rowcount == 1



def list_auth_sessions(username: str, tenant_id: str) -> List[Dict[str, Any]]:
    """Return active, unexpired session metadata for exactly one user and tenant."""
    tenant_id = validate_tenant_id(tenant_id)
    if not username or len(username) > 128:
        raise ValueError("A valid username is required")
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT jti, created_at, expires_at FROM auth_sessions
            WHERE username = ? AND tenant_id = ?
              AND revoked_at IS NULL AND expires_at > ?
            ORDER BY created_at DESC
            """,
            (username, tenant_id, _now()),
        ).fetchall()
    return [{"session_id": row["jti"], "created_at": row["created_at"],
             "expires_at": row["expires_at"]} for row in rows]


def revoke_auth_sessions(
    username: str, tenant_id: str, except_jti: Optional[str] = None
) -> int:
    """Revoke active sessions for one user and tenant, optionally preserving one session."""
    tenant_id = validate_tenant_id(tenant_id)
    if not username or len(username) > 128:
        raise ValueError("A valid username is required")
    now = _now()
    with get_conn() as conn:
        if except_jti is None:
            cursor = conn.execute(
                """UPDATE auth_sessions SET revoked_at = ?
                   WHERE username = ? AND tenant_id = ?
                     AND revoked_at IS NULL AND expires_at > ?""",
                (now, username, tenant_id, now),
            )
        else:
            cursor = conn.execute(
                """UPDATE auth_sessions SET revoked_at = ?
                   WHERE username = ? AND tenant_id = ? AND jti <> ?
                     AND revoked_at IS NULL AND expires_at > ?""",
                (now, username, tenant_id, except_jti, now),
            )
    return cursor.rowcount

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
            "SELECT * FROM api_keys WHERE api_key = ? AND revoked_at IS NULL "
            "AND (expires_at IS NULL OR expires_at > ?)", (digest, _now())
        ).fetchone()
        if row is None:
            # Backward-compatible one-time migration for keys created before
            # hashed-at-rest storage was introduced.
            legacy = conn.execute(
                "SELECT * FROM api_keys WHERE api_key = ? AND revoked_at IS NULL "
                "AND (expires_at IS NULL OR expires_at > ?)", (api_key, _now())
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


def create_api_key(tenant_id: str, permissions: Optional[List[str]] = None, rate_limit: int = 1000, expires_in_days: Optional[int] = 90) -> str:
    """Create a random API key and persist only its one-way lookup digest."""
    if not 1 <= rate_limit <= 100000:
        raise ValueError("rate_limit must be between 1 and 100000")
    api_key = f"rsk_{secrets.token_urlsafe(32)}"
    if expires_in_days is not None and not 1 <= expires_in_days <= 365:
        raise ValueError("expires_in_days must be between 1 and 365, or None")
    perms = permissions or ["read", "predict"]
    created_at = datetime.now(timezone.utc)
    expires_at = (created_at + timedelta(days=expires_in_days)).isoformat() if expires_in_days is not None else None
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO api_keys (api_key, tenant_id, permissions, rate_limit, created_at, revoked_at, expires_at) "
            "VALUES (?, ?, ?, ?, ?, NULL, ?)",
            (_hash_api_key(api_key), tenant_id, ",".join(perms), rate_limit, created_at.isoformat(), expires_at),
        )
    return api_key


def list_api_keys(tenant_id: str) -> List[Dict[str, Any]]:
    """List metadata only for one tenant; never expose stored key digests."""
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT api_key, permissions, rate_limit, created_at, revoked_at, expires_at "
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
                "expires_at": row["expires_at"],
                "status": "revoked" if row["revoked_at"] else ("expired" if row["expires_at"] and row["expires_at"] <= _now() else "active"),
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



def update_api_key_settings(
    tenant_id: str, fingerprint: str, permissions: Optional[List[str]] = None,
    rate_limit: Optional[int] = None,
) -> bool:
    """Update scopes and/or quota for one active key in the specified tenant."""
    import re
    if not re.fullmatch(r"[0-9a-f]{16}", fingerprint or ""):
        return False
    if permissions is None and rate_limit is None:
        return False
    if rate_limit is not None and not 1 <= rate_limit <= 100000:
        return False
    updates = []
    params = []
    if permissions is not None:
        if not permissions or len(set(permissions)) != len(permissions):
            return False
        updates.append("permissions = ?")
        params.append(",".join(permissions))
    if rate_limit is not None:
        updates.append("rate_limit = ?")
        params.append(rate_limit)
    params.extend([tenant_id, fingerprint, _now()])
    with get_conn() as conn:
        result = conn.execute(
            "UPDATE api_keys SET " + ", ".join(updates) +
            " WHERE tenant_id = ? AND substr(api_key, 8, 16) = ? AND revoked_at IS NULL "
            "AND (expires_at IS NULL OR expires_at > ?)",
            tuple(params),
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
        return None
    replacement = f"rsk_{secrets.token_urlsafe(32)}"
    with get_conn() as conn:
        select_sql = (
            "SELECT permissions, rate_limit, expires_at FROM api_keys "
            "WHERE tenant_id = ? AND substr(api_key, 8, 16) = ? AND revoked_at IS NULL "
            "AND (expires_at IS NULL OR expires_at > ?)"
        )
        if _is_postgres():
            # Serialize concurrent rotations so only one caller can replace
            # an active key; the second transaction then observes revocation.
            select_sql += " FOR UPDATE"
        old = conn.execute(select_sql, (tenant_id, fingerprint, _now())).fetchone()
        if old is None:
            return None
        conn.execute(
            "UPDATE api_keys SET revoked_at = ? "
            "WHERE tenant_id = ? AND substr(api_key, 8, 16) = ? AND revoked_at IS NULL",
            (_now(), tenant_id, fingerprint),
        )
        conn.execute(
            "INSERT INTO api_keys (api_key, tenant_id, permissions, rate_limit, created_at, revoked_at, expires_at) "
            "VALUES (?, ?, ?, ?, ?, NULL, ?)",
            (_hash_api_key(replacement), tenant_id, old["permissions"], old["rate_limit"], _now(), old["expires_at"]),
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
    tenant_id = validate_tenant_id(tenant_id)
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 200:
        raise ValueError("limit must be between 1 and 200")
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
        _upsert_alert_notification(conn, tenant_id, result)
    return result


def _upsert_alert_notification(conn, tenant_id: str, alert: Dict[str, Any]) -> None:
    """Persist one tenant-scoped pending notification in the alert transaction."""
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

def get_product_alert_notification_settings(tenant_id: str) -> Dict[str, Any]:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT enabled, min_severity, email_recipient, updated_at "
            "FROM product_alert_notification_settings WHERE tenant_id = ?",
            (tenant_id,),
        ).fetchone()
    if row is None:
        return {
            "tenant_id": tenant_id, "enabled": True, "min_severity": "high",
            "email_recipient": None, "updated_at": None,
        }
    return {
        "tenant_id": tenant_id, "enabled": bool(row["enabled"]),
        "min_severity": row["min_severity"],
        "email_recipient": row["email_recipient"], "updated_at": row["updated_at"],
    }


def update_product_alert_notification_settings(
    tenant_id: str, enabled: bool, min_severity: str,
    email_recipient: Optional[str] = None,
) -> Dict[str, Any]:
    if min_severity not in {"high", "critical"}:
        raise ValueError("min_severity must be high or critical")
    now = _now()
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO product_alert_notification_settings
                (tenant_id, enabled, min_severity, email_recipient, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(tenant_id) DO UPDATE SET
                enabled = excluded.enabled,
                min_severity = excluded.min_severity,
                email_recipient = excluded.email_recipient,
                updated_at = excluded.updated_at
            """,
            (tenant_id, int(enabled), min_severity, email_recipient, now),
        )
    return get_product_alert_notification_settings(tenant_id)


def get_product_alert_notification_outbox(
    tenant_id: str, status: Optional[str] = None, limit: int = 50
) -> List[Dict[str, Any]]:
    if status is not None and status not in {"pending", "processing", "sent", "failed"}:
        raise ValueError("invalid notification status")
    if not 1 <= limit <= 100:
        raise ValueError("limit must be between 1 and 100")
    with get_conn() as conn:
        if status:
            rows = conn.execute(
                """SELECT * FROM product_alert_notification_outbox
                   WHERE tenant_id = ? AND status = ?
                   ORDER BY created_at DESC, id DESC LIMIT ?""",
                (tenant_id, status, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                """SELECT * FROM product_alert_notification_outbox
                   WHERE tenant_id = ?
                   ORDER BY created_at DESC, id DESC LIMIT ?""",
                (tenant_id, limit),
            ).fetchall()
    items = []
    for row in rows:
        item = dict(row)
        item["payload"] = json.loads(item.pop("payload_json"))
        items.append(item)
    return items


def claim_pending_product_alert_notifications(
    limit: int = 20, lease_minutes: int = 5
) -> List[Dict[str, Any]]:
    """Atomically claim due notifications; stale worker leases can be reclaimed."""
    if not 1 <= limit <= 100 or not 1 <= lease_minutes <= 60:
        raise ValueError("invalid claim limit or lease")
    now_dt = datetime.now(timezone.utc)
    now = now_dt.isoformat()
    stale_before = (now_dt - timedelta(minutes=lease_minutes)).isoformat()
    claimed = []
    with get_conn() as conn:
        conn.execute("BEGIN IMMEDIATE")
        rows = conn.execute(
            """
            SELECT * FROM product_alert_notification_outbox
            WHERE (status = 'pending' AND
                   (next_attempt_at IS NULL OR next_attempt_at <= ?))
               OR (status = 'processing' AND processing_started_at <= ?)
            ORDER BY created_at, id LIMIT ?
            """
            + (" FOR UPDATE SKIP LOCKED" if _is_postgres() else ""),
            (now, stale_before, limit),
        ).fetchall()
        for row in rows:
            if row["status"] == "processing":
                conn.execute(
                    """
                    UPDATE product_alert_notification_attempts
                    SET status = 'lease_expired', completed_at = ?,
                        error = 'Worker lease expired before completion'
                    WHERE notification_id = ? AND attempt_number = ?
                      AND status = 'processing'
                    """,
                    (now, row["id"], row["attempts"]),
                )
            cursor = conn.execute(
                """
                UPDATE product_alert_notification_outbox
                SET status = 'processing', attempts = attempts + 1,
                    processing_started_at = ?, updated_at = ?
                WHERE id = ? AND (
                    (status = 'pending' AND
                     (next_attempt_at IS NULL OR next_attempt_at <= ?))
                    OR (status = 'processing' AND processing_started_at <= ?)
                )
                """,
                (now, now, row["id"], now, stale_before),
            )
            if cursor.rowcount != 1:
                continue
            attempt_number = row["attempts"] + 1
            attempt_cursor = conn.execute(
                """
                INSERT INTO product_alert_notification_attempts
                    (notification_id, tenant_id, attempt_number, status, started_at)
                VALUES (?, ?, ?, 'processing', ?)
                RETURNING id
                """,
                (row["id"], row["tenant_id"], attempt_number, now),
            )
            item = dict(row)
            item["attempts"] = attempt_number
            item["attempt_id"] = attempt_cursor.fetchone()["id"]
            item["payload"] = json.loads(item.pop("payload_json"))
            settings = conn.execute(
                "SELECT email_recipient FROM product_alert_notification_settings "
                "WHERE tenant_id = ?",
                (item["tenant_id"],),
            ).fetchone()
            item["email_recipient"] = settings["email_recipient"] if settings else None
            claimed.append(item)
    return claimed


def mark_product_alert_notification_sent(
    tenant_id: str, notification_id: int, attempts: int
) -> bool:
    """Mark delivery only when tenant and current lease attempt both match."""
    tenant_id = validate_tenant_id(tenant_id)
    now = _now()
    with get_conn() as conn:
        cursor = conn.execute(
            """
            UPDATE product_alert_notification_outbox
            SET status = 'sent', sent_at = ?, updated_at = ?,
                last_error = NULL, next_attempt_at = NULL,
                processing_started_at = NULL
            WHERE id = ? AND tenant_id = ? AND attempts = ? AND status = 'processing'
            """,
            (now, now, notification_id, tenant_id, attempts),
        )
        if cursor.rowcount != 1:
            return False
        conn.execute(
            """
            UPDATE product_alert_notification_attempts
            SET status = 'sent', completed_at = ?, error = NULL
            WHERE notification_id = ? AND tenant_id = ?
              AND attempt_number = ? AND status = 'processing'
            """,
            (now, notification_id, tenant_id, attempts),
        )
    return True


def mark_product_alert_notification_failed(
    tenant_id: str,
    notification_id: int,
    attempts: int,
    error: str,
    max_attempts: int = 5,
) -> bool:
    """Schedule retry only for the matching tenant's active lease attempt."""
    tenant_id = validate_tenant_id(tenant_id)
    if max_attempts < 1:
        raise ValueError("max_attempts must be positive")
    now_dt = datetime.now(timezone.utc)
    now = now_dt.isoformat()
    terminal = attempts >= max_attempts
    delay_seconds = min(60 * (2 ** max(attempts - 1, 0)), 3600)
    next_attempt = None if terminal else (
        now_dt + timedelta(seconds=delay_seconds)
    ).isoformat()
    with get_conn() as conn:
        cursor = conn.execute(
            """
            UPDATE product_alert_notification_outbox
            SET status = ?, next_attempt_at = ?, last_error = ?,
                processing_started_at = NULL, updated_at = ?
            WHERE id = ? AND tenant_id = ? AND attempts = ? AND status = 'processing'
            """,
            (
                "failed" if terminal else "pending", next_attempt,
                str(error)[:500], now, notification_id, tenant_id, attempts,
            ),
        )
        if cursor.rowcount != 1:
            return False
        conn.execute(
            """
            UPDATE product_alert_notification_attempts
            SET status = ?, completed_at = ?, error = ?
            WHERE notification_id = ? AND tenant_id = ?
              AND attempt_number = ? AND status = 'processing'
            """,
            (
                "failed" if terminal else "retry_scheduled", now,
                str(error)[:500], notification_id, tenant_id, attempts,
            ),
        )
    return True

def get_product_alert_notification_attempts(
    tenant_id: str, notification_id: int
) -> Optional[List[Dict[str, Any]]]:
    with get_conn() as conn:
        notification = conn.execute(
            "SELECT id FROM product_alert_notification_outbox "
            "WHERE tenant_id = ? AND id = ?",
            (tenant_id, notification_id),
        ).fetchone()
        if notification is None:
            return None
        rows = conn.execute(
            """
            SELECT id, notification_id, attempt_number, status,
                   started_at, completed_at, error
            FROM product_alert_notification_attempts
            WHERE tenant_id = ? AND notification_id = ?
            ORDER BY attempt_number
            """,
            (tenant_id, notification_id),
        ).fetchall()
    return [dict(row) for row in rows]


def get_product_scan_alerts(
    tenant_id: str, status: Optional[str] = None, limit: int = 50
) -> List[Dict[str, Any]]:
    """List alerts for one tenant only; optional status filter."""
    if status is not None and status not in {"open", "acknowledged", "resolved"}:
        raise ValueError("invalid alert status")
    if not 1 <= limit <= 100:
        raise ValueError("limit must be between 1 and 100")
    with get_conn() as conn:
        if status:
            rows = conn.execute(
                """
                SELECT * FROM product_scan_alerts
                WHERE tenant_id = ? AND status = ?
                ORDER BY created_at DESC, id DESC LIMIT ?
                """,
                (tenant_id, status, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT * FROM product_scan_alerts
                WHERE tenant_id = ?
                ORDER BY created_at DESC, id DESC LIMIT ?
                """,
                (tenant_id, limit),
            ).fetchall()
    results = []
    for row in rows:
        item = dict(row)
        item["details"] = json.loads(item.pop("details_json"))
        results.append(item)
    return results


def update_product_scan_alert_status(
    tenant_id: str, alert_id: int, status: str
) -> Optional[Dict[str, Any]]:
    """Update an alert only when it belongs to the authenticated tenant."""
    if status not in {"acknowledged", "resolved"}:
        raise ValueError("status must be acknowledged or resolved")
    with get_conn() as conn:
        cursor = conn.execute(
            """
            UPDATE product_scan_alerts
            SET status = ?, updated_at = ?
            WHERE id = ? AND tenant_id = ?
            """,
            (status, _now(), alert_id, tenant_id),
        )
        if cursor.rowcount == 0:
            return None
        row = conn.execute(
            "SELECT * FROM product_scan_alerts WHERE id = ? AND tenant_id = ?",
            (alert_id, tenant_id),
        ).fetchone()
        result = dict(row)
        result["details"] = json.loads(result.pop("details_json"))
        _upsert_alert_notification(conn, tenant_id, result)
    return result


# --- Products & scans (product authenticity domain) --------------------------

def create_product(serial: str, tenant_id: str, product_name: str) -> Dict[str, Any]:
    tenant_id = validate_tenant_id(tenant_id)
    if not isinstance(serial, str) or not serial or len(serial) > 128:
        raise ValueError("serial must be a non-empty string of at most 128 characters")
    if not isinstance(product_name, str) or not product_name.strip() or len(product_name) > 256:
        raise ValueError("product_name must be a non-empty string of at most 256 characters")
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO products (serial, tenant_id, product_name, created_at) VALUES (?, ?, ?, ?)",
            (serial, tenant_id, product_name.strip(), _now()),
        )
    return get_product(serial, tenant_id)



def get_product(serial: str, tenant_id: str) -> Optional[Dict[str, Any]]:
    """Look up a product only inside the caller's tenant boundary."""
    tenant_id = validate_tenant_id(tenant_id)
    if not isinstance(serial, str) or not serial or len(serial) > 128:
        raise ValueError("serial must be a non-empty string of at most 128 characters")
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM products WHERE serial = ? AND tenant_id = ?",
            (serial, tenant_id),
        ).fetchone()
        return dict(row) if row else None

def record_scan(serial: str, tenant_id: str, latitude: float, longitude: float) -> Dict[str, Any]:
    tenant_id = validate_tenant_id(tenant_id)
    if not isinstance(serial, str) or not serial or len(serial) > 128:
        raise ValueError("serial must be a non-empty string of at most 128 characters")
    if (
        isinstance(latitude, bool) or isinstance(longitude, bool)
        or not isinstance(latitude, (int, float)) or not isinstance(longitude, (int, float))
        or not math.isfinite(float(latitude)) or not math.isfinite(float(longitude))
        or not -90 <= latitude <= 90 or not -180 <= longitude <= 180
    ):
        raise ValueError("scan coordinates must be finite latitude/longitude values")
    with get_conn() as conn:
        product = conn.execute(
            "SELECT 1 FROM products WHERE serial = ? AND tenant_id = ?",
            (serial, tenant_id),
        ).fetchone()
        if product is None:
            raise ValueError("product does not exist for this tenant")
        insert_sql = (
            "INSERT INTO scan_events "
            "(serial, tenant_id, latitude, longitude, scanned_at) "
            "VALUES (?, ?, ?, ?, ?)"
        )
        if _is_postgres():
            insert_sql += " RETURNING id"
        cursor = conn.execute(
            insert_sql, (serial, tenant_id, float(latitude), float(longitude), _now())
        )
        if _is_postgres():
            inserted = cursor.fetchone()
            row_id = inserted["id"] if inserted else None
        else:
            row_id = cursor.lastrowid
        if row_id is None:
            raise RuntimeError("database did not return the inserted scan identifier")
        row = conn.execute(
            "SELECT * FROM scan_events WHERE id = ? AND tenant_id = ?",
            (row_id, tenant_id),
        ).fetchone()
        if row is None:
            raise RuntimeError("scan event could not be read after insertion")
        return dict(row)


def get_scan_history(serial: str, tenant_id: str, limit: int = 200) -> List[Dict[str, Any]]:
    """Return scan history only for the authenticated tenant and valid bounds."""
    tenant_id = validate_tenant_id(tenant_id)
    if not isinstance(serial, str) or not serial or len(serial) > 128:
        raise ValueError("serial must be a non-empty string of at most 128 characters")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 200:
        raise ValueError("limit must be between 1 and 200")
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM scan_events WHERE serial = ? AND tenant_id = ? ORDER BY id DESC LIMIT ?",
            (serial, tenant_id, limit),
        ).fetchall()
        return [dict(r) for r in rows]


# --- API key usage analytics -------------------------------------------------

def record_api_key_usage(tenant_id: str, key_fingerprint: str, allowed: bool) -> None:
    """Increment a tenant/key-scoped minute bucket without storing secrets."""
    if not tenant_id or not key_fingerprint or len(key_fingerprint) > 64:
        raise ValueError("tenant_id and a valid key fingerprint are required")
    bucket = datetime.now(timezone.utc).replace(second=0, microsecond=0).isoformat()
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO api_key_usage_buckets
                (tenant_id, key_fingerprint, bucket_start, requests,
                 allowed_requests, blocked_requests)
            VALUES (?, ?, ?, 1, ?, ?)
            ON CONFLICT(tenant_id, key_fingerprint, bucket_start) DO UPDATE SET
                requests = requests + 1,
                allowed_requests = allowed_requests + excluded.allowed_requests,
                blocked_requests = blocked_requests + excluded.blocked_requests
            """,
            (tenant_id, key_fingerprint, bucket, int(allowed), int(not allowed)),
        )



def evaluate_api_key_anomalies(
    tenant_id: str, window_minutes: int = 60, limit: int = 100,
) -> List[Dict[str, Any]]:
    """Detect blocked-request bursts and sudden traffic spikes for one tenant.

    A spike is at least 20 requests in the latest five minutes and at least
    three times the preceding 55-minute five-minute-equivalent baseline.
    A blocked burst requires at least five blocked requests and a blocked
    fraction of at least 50 percent within the evaluation window.
    """
    if not 5 <= window_minutes <= 1440:
        raise ValueError("window_minutes must be between 5 and 1440")
    if not 1 <= limit <= 100:
        raise ValueError("limit must be between 1 and 100")
    now = datetime.now(timezone.utc)
    cutoff = (now - timedelta(minutes=window_minutes)).isoformat()
    spike_cutoff = (now - timedelta(minutes=5)).isoformat()
    dedup_cutoff = (now - timedelta(minutes=60)).isoformat()
    created = []
    with get_conn() as conn:
        keys = conn.execute(
            "SELECT DISTINCT key_fingerprint FROM api_key_usage_buckets "
            "WHERE tenant_id = ? AND bucket_start >= ? LIMIT ?",
            (tenant_id, cutoff, limit),
        ).fetchall()
        for key_row in keys:
            fingerprint = key_row["key_fingerprint"]
            totals = conn.execute(
                "SELECT COALESCE(SUM(requests), 0) AS requests, "
                "COALESCE(SUM(blocked_requests), 0) AS blocked "
                "FROM api_key_usage_buckets WHERE tenant_id = ? "
                "AND key_fingerprint = ? AND bucket_start >= ?",
                (tenant_id, fingerprint, cutoff),
            ).fetchone()
            recent = conn.execute(
                "SELECT COALESCE(SUM(requests), 0) AS requests "
                "FROM api_key_usage_buckets WHERE tenant_id = ? "
                "AND key_fingerprint = ? AND bucket_start >= ?",
                (tenant_id, fingerprint, spike_cutoff),
            ).fetchone()["requests"]
            baseline = max(0, int(totals["requests"]) - int(recent))
            baseline_per_five = baseline / max(1, (window_minutes - 5) / 5)
            candidates = []
            if recent >= 20 and recent >= max(20, baseline_per_five * 3):
                candidates.append((
                    "request_spike", "high",
                    "Unusual API-key request spike detected",
                    {"recent_5m_requests": int(recent), "baseline_5m_average": round(baseline_per_five, 2)},
                ))
            blocked = int(totals["blocked"])
            requests = int(totals["requests"])
            if blocked >= 5 and requests and blocked / requests >= 0.5:
                candidates.append((
                    "blocked_request_burst", "high",
                    "High proportion of API-key requests were blocked",
                    {"requests": requests, "blocked_requests": blocked, "blocked_fraction": round(blocked / requests, 3)},
                ))
            for alert_type, severity, message, details in candidates:
                existing = conn.execute(
                    "SELECT alert_id FROM api_key_anomaly_alerts "
                    "WHERE tenant_id = ? AND key_fingerprint = ? AND alert_type = ? "
                    "AND status IN ('open', 'acknowledged') AND last_seen_at >= ? "
                    "ORDER BY last_seen_at DESC LIMIT 1",
                    (tenant_id, fingerprint, alert_type, dedup_cutoff),
                ).fetchone()
                stamp = now.isoformat()
                if existing:
                    conn.execute(
                        "UPDATE api_key_anomaly_alerts SET occurrence_count = occurrence_count + 1, "
                        "last_seen_at = ?, details_json = ? WHERE alert_id = ? AND tenant_id = ?",
                        (stamp, json.dumps(details, sort_keys=True), existing["alert_id"], tenant_id),
                    )
                    continue
                alert_id = secrets.token_hex(16)
                conn.execute(
                    "INSERT INTO api_key_anomaly_alerts "
                    "(alert_id, tenant_id, key_fingerprint, alert_type, severity, message, details_json, "
                    "status, occurrence_count, first_seen_at, last_seen_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, 'open', 1, ?, ?)",
                    (alert_id, tenant_id, fingerprint, alert_type, severity, message,
                     json.dumps(details, sort_keys=True), stamp, stamp),
                )
                created.append({
                    "alert_id": alert_id, "tenant_id": tenant_id, "key_fingerprint": fingerprint,
                    "alert_type": alert_type, "severity": severity, "message": message,
                    "details": details, "status": "open", "occurrence_count": 1,
                    "first_seen_at": stamp, "last_seen_at": stamp,
                })
    for alert in created:
        record_security_audit_event(
            tenant_id, "system:api-key-anomaly-detector", "api_key.anomaly_detected",
            alert["key_fingerprint"],
            {"alert_id": alert["alert_id"], "alert_type": alert["alert_type"], **alert["details"]},
        )
    return created


def list_api_key_anomaly_alerts(
    tenant_id: str, status: Optional[str] = "open", limit: int = 100,
) -> List[Dict[str, Any]]:
    """List anomaly alerts for one tenant without exposing key material."""
    if status not in {None, "open", "acknowledged", "resolved"}:
        raise ValueError("invalid alert status")
    if not 1 <= limit <= 200:
        raise ValueError("limit must be between 1 and 200")
    query = "SELECT * FROM api_key_anomaly_alerts WHERE tenant_id = ?"
    params = [tenant_id]
    if status is not None:
        query += " AND status = ?"
        params.append(status)
    query += " ORDER BY last_seen_at DESC LIMIT ?"
    params.append(limit)
    with get_conn() as conn:
        rows = conn.execute(query, tuple(params)).fetchall()
    results = []
    for row in rows:
        item = dict(row)
        item["details"] = json.loads(item.pop("details_json"))
        results.append(item)
    return results


def update_api_key_anomaly_alert_status(
    tenant_id: str, alert_id: str, status: str,
) -> bool:
    """Acknowledge or resolve an alert within its tenant boundary."""
    if status not in {"acknowledged", "resolved"}:
        return False
    stamp = _now()
    with get_conn() as conn:
        result = conn.execute(
            "UPDATE api_key_anomaly_alerts SET status = ?, acknowledged_at = ? "
            "WHERE tenant_id = ? AND alert_id = ? AND status IN ('open', 'acknowledged')",
            (status, stamp if status == "acknowledged" else None, tenant_id, alert_id),
        )
        return result.rowcount == 1
def get_api_key_usage_analytics(
    tenant_id: str, window_hours: int = 24, limit: int = 100
) -> Dict[str, Any]:
    """Return per-key request totals and hourly usage for one tenant."""
    if not 1 <= window_hours <= 720:
        raise ValueError("window_hours must be between 1 and 720")
    if not 1 <= limit <= 100:
        raise ValueError("limit must be between 1 and 100")

    now = datetime.now(timezone.utc)
    cutoff = (now - timedelta(hours=window_hours)).isoformat()
    current_bucket = now.replace(second=0, microsecond=0).isoformat()

    with get_conn() as conn:
        key_rows = conn.execute(
            """
            SELECT api_key, rate_limit, created_at, revoked_at
            FROM api_keys WHERE tenant_id = ?
            ORDER BY created_at DESC LIMIT ?
            """,
            (tenant_id, limit),
        ).fetchall()
        usage_rows = conn.execute(
            """
            SELECT key_fingerprint, bucket_start, requests,
                   allowed_requests, blocked_requests
            FROM api_key_usage_buckets
            WHERE tenant_id = ? AND bucket_start >= ?
            ORDER BY bucket_start ASC
            """,
            (tenant_id, cutoff),
        ).fetchall()

    usage_by_key = {}
    for row in usage_rows:
        fp = row["key_fingerprint"]
        item = usage_by_key.setdefault(fp, {
            "requests": 0, "allowed_requests": 0, "blocked_requests": 0,
            "current_minute_requests": 0, "hourly": {},
        })
        item["requests"] += row["requests"]
        item["allowed_requests"] += row["allowed_requests"]
        item["blocked_requests"] += row["blocked_requests"]
        if row["bucket_start"] == current_bucket:
            item["current_minute_requests"] += row["requests"]
        hour = row["bucket_start"][:13] + ":00:00+00:00"
        series = item["hourly"].setdefault(hour, {
            "requests": 0, "allowed_requests": 0, "blocked_requests": 0,
        })
        series["requests"] += row["requests"]
        series["allowed_requests"] += row["allowed_requests"]
        series["blocked_requests"] += row["blocked_requests"]

    keys = []
    for row in key_rows:
        fingerprint = hashlib.sha256(row["api_key"].encode("utf-8")).hexdigest()[:24]
        usage = usage_by_key.get(fingerprint, {
            "requests": 0, "allowed_requests": 0, "blocked_requests": 0,
            "current_minute_requests": 0, "hourly": {},
        })
        keys.append({
            "fingerprint": fingerprint,
            "rate_limit_per_minute": row["rate_limit"],
            "created_at": row["created_at"],
            "status": "revoked" if row["revoked_at"] else "active",
            "requests": usage["requests"],
            "allowed_requests": usage["allowed_requests"],
            "blocked_requests": usage["blocked_requests"],
            "current_minute_requests": usage["current_minute_requests"],
            "remaining_this_minute": max(
                0, row["rate_limit"] - usage["current_minute_requests"]
            ),
            "hourly": [
                {"hour": hour, **values}
                for hour, values in sorted(usage["hourly"].items())
            ],
        })

    totals = {
        "requests": sum(item["requests"] for item in keys),
        "allowed_requests": sum(item["allowed_requests"] for item in keys),
        "blocked_requests": sum(item["blocked_requests"] for item in keys),
    }
    return {
        "tenant_id": tenant_id,
        "window_hours": window_hours,
        "totals": totals,
        "api_keys": keys,
    }


# --- Tenant security audit trail --------------------------------------------

def record_security_audit_event(
    tenant_id: str, actor: str, action: str,
    target_fingerprint: Optional[str] = None,
    details: Optional[Dict[str, Any]] = None,
) -> None:
    """Append security metadata to the tenant's tamper-evident audit chain."""
    tenant_id = validate_tenant_id(tenant_id)
    if not actor or len(actor) > 128 or not action or len(action) > 64:
        raise ValueError("actor and action are required and must be bounded")
    if target_fingerprint is not None and (
        len(target_fingerprint) > 64
        or not all(ch in "0123456789abcdef" for ch in target_fingerprint)
    ):
        raise ValueError("target_fingerprint must be a lowercase hexadecimal fingerprint")
    safe_details = details or {}
    if not isinstance(safe_details, dict):
        raise ValueError("details must be an object")
    details_json = json.dumps(safe_details, sort_keys=True, separators=(",", ":"))
    created_at = _now()
    with get_conn() as conn:
        if _is_postgres():
            conn.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(?, 0))", (tenant_id,)
            )
        else:
            conn.execute("BEGIN IMMEDIATE")
        previous = conn.execute(
            "SELECT event_hash FROM security_audit_events WHERE tenant_id = ? ORDER BY id DESC LIMIT 1",
            (tenant_id,),
        ).fetchone()
        previous_hash = previous["event_hash"] if previous else None
        event_hash = calculate_audit_event_hash(
            tenant_id, actor, action, target_fingerprint, details_json, created_at, previous_hash
        )
        conn.execute(
            """INSERT INTO security_audit_events
               (tenant_id, actor, action, target_fingerprint, details_json,
                created_at, previous_hash, event_hash)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (tenant_id, actor, action, target_fingerprint, details_json,
             created_at, previous_hash, event_hash),
        )


def get_security_audit_events(
    tenant_id: str, limit: int = 50, offset: int = 0
) -> List[Dict[str, Any]]:
    """Read audit events for one tenant only; newest events are returned first."""
    tenant_id = validate_tenant_id(tenant_id)
    if not 1 <= limit <= 200 or offset < 0:
        raise ValueError("limit must be 1-200 and offset must be non-negative")
    with get_conn() as conn:
        rows = conn.execute(
            """SELECT id, tenant_id, actor, action, target_fingerprint,
                      details_json, created_at, previous_hash, event_hash
               FROM security_audit_events
               WHERE tenant_id = ?
               ORDER BY id DESC LIMIT ? OFFSET ?""",
            (tenant_id, limit, offset),
        ).fetchall()
    events = []
    for row in rows:
        item = dict(row)
        item["details"] = json.loads(item.pop("details_json"))
        events.append(item)
    return events


def verify_security_audit_chain(tenant_id: str) -> Dict[str, Any]:
    """Verify every retained event and link for one tenant, oldest first."""
    tenant_id = validate_tenant_id(tenant_id)
    with get_conn() as conn:
        rows = conn.execute(
            """SELECT id, tenant_id, actor, action, target_fingerprint,
                      details_json, created_at, previous_hash, event_hash
               FROM security_audit_events WHERE tenant_id = ? ORDER BY id ASC""",
            (tenant_id,),
        ).fetchall()
    expected_previous = None
    head_hash = None
    for row in rows:
        item = dict(row)
        expected_hash = calculate_audit_event_hash(
            item["tenant_id"], item["actor"], item["action"],
            item["target_fingerprint"], item["details_json"],
            item["created_at"], expected_previous,
        )
        if item["previous_hash"] != expected_previous or item["event_hash"] != expected_hash:
            return {"valid": False, "checked_events": len(rows),
                    "first_invalid_event_id": item["id"], "head_hash": head_hash}
        expected_previous = item["event_hash"]
        head_hash = item["event_hash"]
    return {"valid": True, "checked_events": len(rows),
            "first_invalid_event_id": None, "head_hash": head_hash}
