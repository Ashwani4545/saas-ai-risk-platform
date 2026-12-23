"""Regression tests for process-wide PostgreSQL pool lifecycle."""
from core import db


def test_close_postgres_pool_closes_and_clears_global_pool(monkeypatch):
    class FakePool:
        def __init__(self):
            self.closed = False

        def close(self):
            self.closed = True

    pool = FakePool()
    monkeypatch.setattr(db, "_postgres_pool", pool)

    db.close_postgres_pool()

    assert pool.closed is True
    assert db._postgres_pool is None


def test_close_postgres_pool_is_safe_when_pool_was_never_opened(monkeypatch):
    monkeypatch.setattr(db, "_postgres_pool", None)
    db.close_postgres_pool()
    assert db._postgres_pool is None
