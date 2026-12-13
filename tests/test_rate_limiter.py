"""Unit tests for memory and Redis-backed rate limiting."""
import pytest
import time
from datetime import datetime, timedelta, timezone

from auth.security import RateLimiter


class FakeRedis:
    def __init__(self):
        self.values = {}

    def eval(self, script, key_count, key, ttl):
        self.values[key] = self.values.get(key, 0) + 1
        return self.values[key]


def test_memory_limiter_allows_limit_then_blocks():
    limiter = RateLimiter()
    assert limiter.check_rate_limit("tenant:key", limit=2)
    assert limiter.check_rate_limit("tenant:key", limit=2)
    assert not limiter.check_rate_limit("tenant:key", limit=2)


def test_memory_limiter_keeps_tenants_and_keys_isolated():
    limiter = RateLimiter()
    assert limiter.check_rate_limit("tenant-a:key-a", limit=1)
    assert limiter.check_rate_limit("tenant-b:key-a", limit=1)
    assert limiter.check_rate_limit("tenant-a:key-b", limit=1)


def test_redis_limiter_uses_atomic_counter_and_blocks_over_limit():
    redis = FakeRedis()
    limiter = RateLimiter(backend="redis", redis_client=redis)
    assert limiter.check_rate_limit("tenant:key", limit=2)
    assert limiter.check_rate_limit("tenant:key", limit=2)
    assert not limiter.check_rate_limit("tenant:key", limit=2)


def test_redis_limiter_fails_instead_of_silently_falling_back():
    class BrokenRedis:
        def eval(self, *args):
            raise ConnectionError("redis unavailable")

    limiter = RateLimiter(backend="redis", redis_client=BrokenRedis())
    with pytest.raises(ConnectionError):
        limiter.check_rate_limit("tenant:key", limit=2)


def test_invalid_limits_are_rejected():
    limiter = RateLimiter()
    with pytest.raises(ValueError):
        limiter.check_rate_limit("tenant:key", limit=0)



def test_memory_limiter_periodically_removes_expired_identity_keys():
    limiter = RateLimiter()
    now = datetime.now(timezone.utc)
    limiter._requests["expired-client"] = [now - timedelta(seconds=61)]
    limiter._window_seconds["expired-client"] = 60
    limiter._requests["active-client"] = [now - timedelta(seconds=100)]
    limiter._window_seconds["active-client"] = 300
    # Force the periodic sweep regardless of the CI runner's system uptime.
    limiter._last_cleanup = time.monotonic() - 61

    assert limiter.check_rate_limit("new-client", limit=2)

    assert "expired-client" not in limiter._requests
    assert "expired-client" not in limiter._window_seconds
    assert "active-client" in limiter._requests
