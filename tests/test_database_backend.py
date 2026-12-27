"""Unit tests for the optional PostgreSQL compatibility layer."""

import pytest

from core import db

from core.db import (
    _PostgresConnection,
    _prepare_postgres_schema,
    _prepare_postgres_sql,
)


def test_postgres_query_translation_preserves_parameterization():
    query = (
        "UPDATE product_scan_alerts SET risk_score = MAX(risk_score, ?) "
        "WHERE tenant_id = ?"
    )
    translated = _prepare_postgres_sql(query)
    assert translated == (
        "UPDATE product_scan_alerts SET risk_score = GREATEST(risk_score, %s) "
        "WHERE tenant_id = %s"
    )


def test_postgres_query_translation_supports_migrations_and_transactions():
    assert _prepare_postgres_sql("BEGIN IMMEDIATE") == "BEGIN"
    assert _prepare_postgres_sql(
        "ALTER TABLE api_keys ADD COLUMN revoked_at TEXT"
    ) == "ALTER TABLE api_keys ADD COLUMN IF NOT EXISTS revoked_at TEXT"


def test_postgres_schema_converts_autoincrement_primary_keys():
    schema = """
        CREATE TABLE audit (id INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id TEXT);
        CREATE TABLE events (id INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id TEXT);
    """
    converted = _prepare_postgres_schema(schema)
    assert converted.count("BIGSERIAL PRIMARY KEY") == 2
    assert "AUTOINCREMENT" not in converted


class _FakeCursor:
    def __init__(self, query, params):
        self.query = query
        self.params = params


class _FakeConnection:
    def __init__(self):
        self.executed = []
        self.commits = 0
        self.rollbacks = 0
        self.closed = 0
        self.fail_commit = False

    def execute(self, query, params=()):
        self.executed.append((query, params))
        return _FakeCursor(query, params)

    def commit(self):
        self.commits += 1
        if self.fail_commit:
            raise RuntimeError("commit failed")

    def rollback(self):
        self.rollbacks += 1

    def close(self):
        self.closed += 1


def test_postgres_connection_wrapper_translates_queries_and_splits_schema():
    raw = _FakeConnection()
    connection = _PostgresConnection(raw)
    connection.execute("SELECT * FROM users WHERE username = ?", ("alice",))
    connection.executescript("CREATE TABLE a (id INTEGER); CREATE TABLE b (id INTEGER);")
    assert raw.executed[0] == ("SELECT * FROM users WHERE username = %s", ("alice",))
    assert raw.executed[1][0] == "CREATE TABLE a (id INTEGER)"
    assert raw.executed[2][0] == "CREATE TABLE b (id INTEGER)"



def test_postgres_connection_wrapper_returns_pooled_connection_once():
    raw = _FakeConnection()
    released = []
    connection = _PostgresConnection(raw, release=released.append)

    connection.close()
    connection.close()

    assert released == [raw]
    assert raw.executed == []



def test_get_conn_rolls_back_postgres_transaction_when_operation_fails(monkeypatch):
    raw = _FakeConnection()
    wrapped = _PostgresConnection(raw)
    monkeypatch.setattr(db, "_is_postgres", lambda: True)
    monkeypatch.setattr(db, "_connect", lambda: wrapped)

    with pytest.raises(RuntimeError, match="operation failed"):
        with db.get_conn():
            raise RuntimeError("operation failed")

    assert raw.rollbacks == 1
    assert raw.commits == 0
    assert raw.closed == 1


def test_get_conn_commits_postgres_transaction_on_success(monkeypatch):
    raw = _FakeConnection()
    wrapped = _PostgresConnection(raw)
    monkeypatch.setattr(db, "_is_postgres", lambda: True)
    monkeypatch.setattr(db, "_connect", lambda: wrapped)

    with db.get_conn():
        pass

    assert raw.commits == 1
    assert raw.rollbacks == 0
    assert raw.closed == 1



def test_get_conn_rolls_back_when_postgres_commit_fails(monkeypatch):
    raw = _FakeConnection()
    raw.fail_commit = True
    wrapped = _PostgresConnection(raw)
    monkeypatch.setattr(db, "_is_postgres", lambda: True)
    monkeypatch.setattr(db, "_connect", lambda: wrapped)

    with pytest.raises(RuntimeError, match="commit failed"):
        with db.get_conn():
            pass

    assert raw.commits == 1
    assert raw.rollbacks == 1
    assert raw.closed == 1
