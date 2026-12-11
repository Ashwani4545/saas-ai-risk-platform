"""Unit tests for memory and Redis-backed rate limiting."""
import pytest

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
