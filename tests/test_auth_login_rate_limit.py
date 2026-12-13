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
    assert len(limiter.calls) == 2
    ip_key, ip_limit, ip_window = limiter.calls[0]
    account_key, account_limit, account_window = limiter.calls[1]
    assert ip_key.startswith("auth:login:ip:")
    assert (ip_limit, ip_window) == (10, 300)
    assert account_key.startswith("auth:login:account:")
    assert (account_limit, account_window) == (20, 900)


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


def test_login_also_enforces_hashed_account_attempt_limit(monkeypatch):
    import api.main as api_module

    limiter = FakeRateLimiter()
    monkeypatch.setattr(api_module, "rate_limiter", limiter)
    monkeypatch.setattr(api_module, "authenticate_user", lambda username, password: None)

    response = client.post(
        "/auth/login",
        json={"username": "Example.User", "password": "wrong-password"},
    )

    assert response.status_code == 401
    assert len(limiter.calls) == 2
    ip_key, ip_limit, ip_window = limiter.calls[0]
    account_key, account_limit, account_window = limiter.calls[1]
    assert ip_key.startswith("auth:login:ip:")
    assert (ip_limit, ip_window) == (10, 300)
    assert account_key.startswith("auth:login:account:")
    assert "Example.User" not in account_key
    assert len(account_key.rsplit(":", 1)[-1]) == 32
    assert (account_limit, account_window) == (20, 900)


def test_login_stops_when_account_limit_is_exceeded(monkeypatch):
    import api.main as api_module

    class AccountLimitedRateLimiter(FakeRateLimiter):
        def check_rate_limit(self, key, limit, window_seconds):
            self.calls.append((key, limit, window_seconds))
            return key.startswith("auth:login:ip:")

    limiter = AccountLimitedRateLimiter()
    monkeypatch.setattr(api_module, "rate_limiter", limiter)

    def authentication_must_not_run(*args, **kwargs):
        raise AssertionError("authentication must stop after account quota is exceeded")

    monkeypatch.setattr(api_module, "authenticate_user", authentication_must_not_run)

    response = client.post(
        "/auth/login",
        json={"username": "target-user", "password": "wrong-password"},
    )

    assert response.status_code == 429
    assert response.headers["retry-after"] == "900"
    assert len(limiter.calls) == 2



def test_login_does_not_trust_unverified_forwarded_for_header(monkeypatch):
    import api.main as api_module

    limiter = FakeRateLimiter()
    monkeypatch.setattr(api_module, "rate_limiter", limiter)
    monkeypatch.setattr(api_module, "authenticate_user", lambda username, password: None)

    response = client.post(
        "/auth/login",
        json={"username": "proxy-test", "password": "wrong-password"},
        headers={"X-Forwarded-For": "203.0.113.77"},
    )

    assert response.status_code == 401
    assert len(limiter.calls) == 2
    ip_key = limiter.calls[0][0]
    assert ip_key == "auth:login:ip:testclient"
    assert "203.0.113.77" not in ip_key
