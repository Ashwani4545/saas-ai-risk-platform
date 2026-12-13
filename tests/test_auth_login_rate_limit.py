"""Regression tests for brute-force protection on the login endpoint."""
from fastapi.testclient import TestClient

from api.main import app

client = TestClient(app)


class FakeRateLimiter:
    def __init__(self, allowed=True, backend="memory", error=None):
        self.allowed = allowed
        self.backend = backend
        self.error = error
        self.calls = []

    def check_rate_limit(self, key, limit, window_seconds):
        self.calls.append((key, limit, window_seconds))
        if self.error:
            raise self.error
        return self.allowed


def test_login_attempts_are_counted_even_when_credentials_are_invalid(monkeypatch):
    import api.main as api_module

    limiter = FakeRateLimiter()
    monkeypatch.setattr(api_module, "rate_limiter", limiter)
    monkeypatch.setattr(api_module, "authenticate_user", lambda username, password: None)

    response = client.post(
        "/auth/login",
        json={"username": "not-a-user", "password": "wrong-password"},
    )

    assert response.status_code == 401
    assert len(limiter.calls) == 1
    key, limit, window = limiter.calls[0]
    assert key.startswith("auth:login:ip:")
    assert limit == 10
    assert window == 300


def test_login_returns_429_when_client_ip_exceeds_attempt_limit(monkeypatch):
    import api.main as api_module

    limiter = FakeRateLimiter(allowed=False)
    monkeypatch.setattr(api_module, "rate_limiter", limiter)

    def authentication_must_not_run(*args, **kwargs):
        raise AssertionError("authentication must stop after the rate limit is exceeded")

    monkeypatch.setattr(api_module, "authenticate_user", authentication_must_not_run)

    response = client.post(
        "/auth/login",
        json={"username": "admin", "password": "admin123"},
    )

    assert response.status_code == 429
    assert response.headers["retry-after"] == "300"


def test_login_fails_closed_when_redis_rate_limiter_is_unavailable(monkeypatch):
    import api.main as api_module

    limiter = FakeRateLimiter(
        backend="redis",
        error=ConnectionError("redis unavailable"),
    )
    monkeypatch.setattr(api_module, "rate_limiter", limiter)

    response = client.post(
        "/auth/login",
        json={"username": "admin", "password": "admin123"},
    )

    assert response.status_code == 503
    assert response.headers["retry-after"] == "5"


def test_failed_login_is_audited_without_recording_credentials(monkeypatch):
    import api.main as api_module

    events = []
    monkeypatch.setattr(api_module, "authenticate_user", lambda username, password: None)
    monkeypatch.setattr(
        api_module.db,
        "get_user",
        lambda username: {"tenant_id": "tenant_demo", "is_active": True},
    )
    monkeypatch.setattr(
        api_module.db,
        "record_security_audit_event",
        lambda *args, **kwargs: events.append((args, kwargs)),
    )

    response = client.post(
        "/auth/login",
        json={"username": "known-user", "password": "never-store-this"},
    )

    assert response.status_code == 401
    assert len(events) == 1
    args, kwargs = events[0]
    assert args == ("tenant_demo", "known-user", "auth.login.failure")
    assert kwargs == {"details": {"reason": "invalid_credentials"}}
    assert "never-store-this" not in repr(events)


def test_failed_login_remains_401_when_audit_storage_fails(monkeypatch):
    import api.main as api_module

    monkeypatch.setattr(api_module, "authenticate_user", lambda username, password: None)
    monkeypatch.setattr(
        api_module.db,
        "get_user",
        lambda username: {"tenant_id": "tenant_demo"},
    )

    def audit_must_not_break_authentication(*args, **kwargs):
        raise RuntimeError("audit database unavailable")

    monkeypatch.setattr(
        api_module.db, "record_security_audit_event", audit_must_not_break_authentication
    )

    response = client.post(
        "/auth/login",
        json={"username": "known-user", "password": "wrong-password"},
    )

    assert response.status_code == 401
