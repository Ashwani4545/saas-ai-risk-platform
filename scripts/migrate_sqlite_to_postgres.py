"""One-time, fail-safe migration from the local SQLite database to PostgreSQL.

Run with DATABASE_URL pointing at an empty PostgreSQL database and
SEED_DEMO_DATA=false. The source SQLite file is never modified.
"""
import argparse
import os
import sqlite3
from typing import List

from core.config import DATABASE_URL, SEED_DEMO_DATA
from core.db import init_db


def migrate_sqlite_to_postgres(source_path: str) -> int:
    if not DATABASE_URL:
        raise RuntimeError("Set DATABASE_URL to the destination PostgreSQL database.")
    if SEED_DEMO_DATA:
        raise RuntimeError("Set SEED_DEMO_DATA=false before migrating production data.")
    if not os.path.isfile(source_path):
        raise FileNotFoundError(source_path)

    try:
        import psycopg
        from psycopg import sql
        from psycopg.rows import dict_row
    except ImportError as exc:
        raise RuntimeError("Install requirements to use the PostgreSQL migration tool.") from exc

    # Create/upgrade the destination schema before copying rows. Seeding is
    # disabled above so no demo accounts can be introduced into production.
    init_db()

    source = sqlite3.connect(f"file:{os.path.abspath(source_path)}?mode=ro", uri=True)
    source.row_factory = sqlite3.Row
    try:
        table_rows = source.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
        tables: List[str] = [row["name"] for row in table_rows]
        dependency_order = [
            "tenants", "users", "api_keys", "api_key_usage_buckets",
            "security_audit_events", "predictions", "products", "scan_events",
            "product_scan_alerts", "product_alert_notification_settings",
            "product_alert_notification_outbox", "product_alert_notification_attempts",
        ]
        tables.sort(key=lambda name: dependency_order.index(name) if name in dependency_order else len(dependency_order))

        with psycopg.connect(DATABASE_URL, row_factory=dict_row, connect_timeout=5) as target:
            with target.cursor() as cursor:
                for table in tables:
                    exists = cursor.execute(
                        "SELECT to_regclass(%s) AS relation", (f"public.{table}",)
                    ).fetchone()["relation"]
                    if exists is None:
                        raise RuntimeError(f"Destination table {table!r} is missing; schema initialization failed.")
                    count = cursor.execute(
                        sql.SQL("SELECT COUNT(*) AS count FROM {}").format(sql.Identifier(table))
                    ).fetchone()["count"]
                    if count:
                        raise RuntimeError(
                            f"Destination table {table!r} is not empty. "
                            "Migration stopped without importing data."
                        )

                copied = 0
                for table in tables:
                    quoted_table = chr(34) + table.replace(chr(34), chr(34) * 2) + chr(34)
                    source_columns = [
                        row["name"] for row in source.execute(
                            f"PRAGMA table_info({quoted_table})"
                        ).fetchall()
                    ]
                    if table == "product_scan_alerts" and "last_seen_at" in source_columns:
                        selected_columns = [
                            f"COALESCE(last_seen_at, updated_at) AS last_seen_at"
                            if column == "last_seen_at" else chr(34) + column.replace(chr(34), chr(34) * 2) + chr(34)
                            for column in source_columns
                        ]
                        rows = source.execute(
                            f"SELECT {', '.join(selected_columns)} FROM {quoted_table}"
                        ).fetchall()
                    elif table == "product_scan_alerts" and "updated_at" in source_columns:
                        rows = source.execute(
                            f"SELECT *, updated_at AS last_seen_at FROM {quoted_table}"
                        ).fetchall()
                    else:
                        rows = source.execute(f"SELECT * FROM {quoted_table}").fetchall()
                    if not rows:
                        continue
                    columns = list(rows[0].keys())
                    statement = sql.SQL("INSERT INTO {} ({}) VALUES ({})").format(
                        sql.Identifier(table),
                        sql.SQL(", ").join(sql.Identifier(column) for column in columns),
                        sql.SQL(", ").join(sql.Placeholder() for _ in columns),
                    )
                    cursor.executemany(
                        statement,
                        [tuple(row[column] for column in columns) for row in rows],
                    )
                    copied += len(rows)

                    if "id" in columns:
                        cursor.execute(
                            sql.SQL(
                                "SELECT setval(pg_get_serial_sequence(%s, 'id'), "
                                "COALESCE(MAX(id), 1), MAX(id) IS NOT NULL) FROM {}"
                            ).format(sql.Identifier(table)),
                            (table,),
                        )
            target.commit()
        return copied
    finally:
        source.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sqlite-path", default="data/app.db")
    args = parser.parse_args()
    copied = migrate_sqlite_to_postgres(args.sqlite_path)
    print(f"Migration completed: copied {copied} rows. SQLite source was left unchanged.")


if __name__ == "__main__":
    main()
