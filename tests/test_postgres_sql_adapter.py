"""Regression tests for PostgreSQL SQL compatibility rewriting."""

from core.db import _prepare_postgres_sql


def test_add_column_rewrite_does_not_duplicate_if_not_exists():
    statement = "ALTER TABLE api_keys ADD COLUMN IF NOT EXISTS expires_at TEXT"
    assert _prepare_postgres_sql(statement) == statement


def test_add_column_rewrite_adds_if_not_exists_when_missing():
    statement = "ALTER TABLE api_keys ADD COLUMN revoked_at TEXT"
    assert _prepare_postgres_sql(statement) == (
        "ALTER TABLE api_keys ADD COLUMN IF NOT EXISTS revoked_at TEXT"
    )


def test_postgres_rewrite_preserves_existing_placeholder_and_transaction_behavior():
    statement = "UPDATE products SET risk_score = MAX(risk_score, ?) WHERE serial = ?"
    assert _prepare_postgres_sql(statement) == (
        "UPDATE products SET risk_score = GREATEST(risk_score, %s) WHERE serial = %s"
    )
