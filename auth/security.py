"""Authentication and security middleware."""
import hashlib
import time
import secrets
import threading
from datetime import datetime, timedelta, timezone
from typing import Optional, Dict, Any

import jwt
from fastapi import Request, HTTPException, Depends, status
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials, APIKeyHeader

from core import db
from core.tenancy import validate_tenant_id
from core.config import (
    JWT_SECRET_KEY, JWT_ALGORITHM, ACCESS_TOKEN_EXPIRE_MINUTES,
    RATE_LIMIT_BACKEND, REDIS_URL,
)

API_KEY_HEADER = "X-API-Key"
bearer_scheme = HTTPBearer(auto_error=False)
api_key_header = APIKeyHeader(name=API_KEY_HEADER, auto_error=False)


class AuthenticationError(HTTPException):
    def __init__(self, detail: str = "Authentication failed"):
        super().__init__(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=detail,
            headers={"WWW-Authenticate": "Bearer"},
        )


class AuthorizationError(HTTPException):
    def __init__(self, detail: str = "Insufficient permissions"):
        super().__init__(status_code=status.HTTP_403_FORBIDDEN, detail=detail)


class TokenPayload:
    def __init__(self, sub: str, tenant_id: str, roles: list, exp: datetime, jti: Optional[str] = None):
        self.sub = sub
        self.tenant_id = tenant_id
        self.roles = roles
        self.exp = exp
        self.jti = jti


def create_access_token(username: str, tenant_id: str, roles: list, expires_delta: timedelta = None) -> str:
    expire = datetime.now(timezone.utc) + (expires_delta or timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES))
    jti = secrets.token_urlsafe(32)
    db.create_auth_session(jti, username, tenant_id, expire.isoformat())
    payload = {
        "sub": username, "tenant_id": tenant_id, "roles": roles,
        "exp": expire, "jti": jti,
    }
    return jwt.encode(payload, JWT_SECRET_KEY, algorithm=JWT_ALGORITHM)


def decode_access_token(token: str) -> TokenPayload:
    try:
        payload = jwt.decode(
            token,
            JWT_SECRET_KEY,
            algorithms=[JWT_ALGORITHM],
            options={"require": ["exp", "sub", "tenant_id", "roles", "jti"]},
        )
    except jwt.ExpiredSignatureError:
        raise AuthenticationError("Token has expired")
    except jwt.InvalidTokenError:
        raise AuthenticationError("Invalid token")

    if (
        not isinstance(payload.get("sub"), str)
        or not payload["sub"].strip()
        or not isinstance(payload.get("roles"), list)
        or not all(isinstance(role, str) for role in payload["roles"])
        or not isinstance(payload.get("jti"), str)
        or not payload["jti"]
    ):
        raise AuthenticationError("Invalid token claims")
    try:
        tenant_id = validate_tenant_id(payload.get("tenant_id"))
    except ValueError as exc:
        raise AuthenticationError("Invalid token claims") from exc

    # Session state is authoritative; never accept a token when it cannot be checked.
    try:
        active = db.is_auth_session_active(
            payload["jti"], payload["sub"], tenant_id
        )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication session store unavailable",
            headers={"Retry-After": "5"},
        ) from exc
    if not active:
        raise AuthenticationError("Session has been revoked or is no longer active")

    return TokenPayload(
        sub=payload.get("sub"),
        tenant_id=tenant_id,
        roles=payload.get("roles", []),
        exp=datetime.fromtimestamp(payload.get("exp"), tz=timezone.utc),
        jti=payload.get("jti"),
    )


def authenticate_user(username: str, password: str) -> Optional[Dict[str, Any]]:
    """Authenticate against the persisted user store (SQLite)."""
    user = db.get_user(username)
    if not user or not user.get("is_active"):
        return None
    stored_hash = user["password_hash"]
    if not db.verify_password(password, stored_hash):
        return None
    if not stored_hash.startswith("pbkdf2_sha256$"):
        db.update_user_password_hash(username, db._hash_password(password))
    user["roles"] = user["roles"].split(",")
    return user


def validate_api_key(api_key: str) -> Optional[Dict[str, Any]]:
    key_data = db.get_api_key(api_key)
    if not key_data:
        return None
    key_data["permissions"] = key_data["permissions"].split(",")
    return key_data


def generate_api_key(tenant_id: str, permissions: Optional[list] = None, rate_limit: int = 1000, expires_in_days: Optional[int] = 90) -> str:
    return db.create_api_key(
        tenant_id, permissions, rate_limit=rate_limit, expires_in_days=expires_in_days
    )


async def get_current_user(
    credentials: HTTPAuthorizationCredentials = Depends(bearer_scheme),
    api_key: str = Depends(api_key_header),
) -> Dict[str, Any]:
    """Resolve a principal from a JWT or a persisted API key."""
    if credentials:
        token_data = decode_access_token(credentials.credentials)
        # JWT claims are signed snapshots, not the live authorization source.
        # Re-read the account on every request so deactivation, tenant changes,
        # and role changes take effect immediately rather than at token expiry.
        try:
            account = db.get_user(token_data.sub)
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Authentication account store unavailable",
                headers={"Retry-After": "5"},
            ) from exc
        if (
            not account
            or not account.get("is_active")
            or account.get("tenant_id") != token_data.tenant_id
        ):
            raise AuthenticationError("Account is inactive or no longer available")
        stored_roles = account.get("roles", [])
        if isinstance(stored_roles, str):
            current_roles = [role.strip() for role in stored_roles.split(",") if role.strip()]
        elif isinstance(stored_roles, list) and all(isinstance(role, str) for role in stored_roles):
            current_roles = stored_roles
        else:
            raise AuthenticationError("Invalid account authorization state")
        return {
            "username": token_data.sub,
            "tenant_id": token_data.tenant_id,
            "roles": current_roles,
            "auth_method": "jwt",
            "session_id": token_data.jti,
        }

    if api_key:
        key_data = validate_api_key(api_key)
        if key_data:
            # The stored digest is safe to use as a non-reversible rate-limit identity.
            digest = key_data["api_key"]
            fingerprint = hashlib.sha256(digest.encode("utf-8")).hexdigest()[:24]
            return {
                "username": "api_user",
                "tenant_id": key_data["tenant_id"],
                "roles": key_data.get("permissions", []),
                "auth_method": "api_key",
                "api_key_fingerprint": fingerprint,
                "api_key_rate_limit": int(key_data.get("rate_limit", 1000)),
            }
        raise AuthenticationError("Invalid API key")

    raise AuthenticationError("No authentication credentials provided")


def require_role(required_role: str):
    async def role_checker(user: Dict = Depends(get_current_user)):
        if required_role not in user.get("roles", []):
            raise AuthorizationError(f"Role '{required_role}' required")
        return user
    return role_checker


def require_permission(permission: str):
    async def permission_checker(user: Dict = Depends(get_current_user)):
        roles = user.get("roles", [])
        # The built-in JWT "user" role is read-only; API-key scopes stay explicit.
        has_permission = (
            permission in roles
            or "admin" in roles
            or (permission == "read" and user.get("auth_method") == "jwt" and "user" in roles)
        )
        if not has_permission:
            raise AuthorizationError(f"Permission '{permission}' required")
        return user
    return permission_checker


def require_permission_and_rate_limit(permission: str):
    """Enforce an endpoint scope before consuming the principal's rate-limit quota."""
    async def permission_rate_limiter(
        request: Request,
        user: Dict = Depends(require_permission(permission)),
    ):
        return await check_rate_limit(request, user)
    return permission_rate_limiter


class RateLimiter:
    """Sliding-window memory limiter or atomic, shared Redis fixed-window limiter."""

    _REDIS_SCRIPT = """
    local count = redis.call('INCR', KEYS[1])
    if count == 1 then
        redis.call('EXPIRE', KEYS[1], ARGV[1])
    end
    return count
    """

    def __init__(self, backend: str = "memory", redis_url: Optional[str] = None, redis_client=None):
        if backend not in {"memory", "redis"}:
            raise ValueError("RATE_LIMIT_BACKEND must be 'memory' or 'redis'")
        self.backend = backend
        self.redis_url = redis_url
        self._redis = redis_client
        self._requests: Dict[str, list] = {}
        self._memory_lock = threading.Lock()
        self._window_seconds: Dict[str, int] = {}
        self._last_cleanup = time.monotonic()

    def _cleanup_expired_memory_keys(self, now: datetime) -> None:
        """Remove inactive keys periodically so arbitrary client identities cannot grow memory forever."""
        for tracked_key, timestamps in list(self._requests.items()):
            tracked_window = self._window_seconds.get(tracked_key, 60)
            cutoff = now - timedelta(seconds=tracked_window)
            timestamps[:] = [timestamp for timestamp in timestamps if timestamp > cutoff]
            if not timestamps:
                self._requests.pop(tracked_key, None)
                self._window_seconds.pop(tracked_key, None)

    def _get_redis(self):
        if self._redis is None:
            if not self.redis_url:
                raise RuntimeError("REDIS_URL is required when RATE_LIMIT_BACKEND=redis")
            try:
                from redis import Redis
            except ImportError as exc:
                raise RuntimeError("Install the redis package to use the Redis rate limiter") from exc
            self._redis = Redis.from_url(self.redis_url, socket_connect_timeout=2, socket_timeout=2)
        return self._redis

    def check_rate_limit(self, key: str, limit: int = 100, window_seconds: int = 60) -> bool:
        if limit < 1 or window_seconds < 1:
            raise ValueError("limit and window_seconds must be positive")
        if self.backend == "redis":
            # Aligned fixed windows are atomic across workers/instances.
            bucket = int(time.time() // window_seconds)
            redis_key = f"risk-platform:rate-limit:{key}:{bucket}"
            count = self._get_redis().eval(self._REDIS_SCRIPT, 1, redis_key, window_seconds + 1)
            return int(count) <= limit

        # Protect the in-process sliding window: concurrent worker threads must
        # not both observe the same remaining quota and exceed the configured limit.
        with self._memory_lock:
            now = datetime.now(timezone.utc)
            self._window_seconds[key] = window_seconds
            bucket = self._requests.setdefault(key, [])
            window_start = now - timedelta(seconds=window_seconds)
            bucket[:] = [timestamp for timestamp in bucket if timestamp > window_start]

            # Sweep expired identities at most once per minute.
            monotonic_now = time.monotonic()
            if monotonic_now - self._last_cleanup >= 60:
                self._cleanup_expired_memory_keys(now)
                self._last_cleanup = monotonic_now
                self._window_seconds[key] = window_seconds
                bucket = self._requests.setdefault(key, [])

            if len(bucket) >= limit:
                return False
            bucket.append(now)
            return True


rate_limiter = RateLimiter(backend=RATE_LIMIT_BACKEND, redis_url=REDIS_URL)


async def check_rate_limit(request: Request, user: Dict = Depends(get_current_user)):
    """Apply an API-key-specific quota or the existing authenticated-user quota."""
    if user["auth_method"] == "api_key":
        key = f"tenant:{user['tenant_id']}:api-key:{user['api_key_fingerprint']}"
        limit = user["api_key_rate_limit"]
    else:
        host = request.client.host if request.client else "unknown"
        key = f"tenant:{user['tenant_id']}:jwt:{host}"
        limit = 300

    try:
        allowed = rate_limiter.check_rate_limit(key, limit=limit)
    except Exception as exc:
        # A configured shared backend must not silently fall back to per-process limits.
        if rate_limiter.backend == "redis":
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Rate limiting service unavailable",
                headers={"Retry-After": "5"},
            ) from exc
        raise

    if user["auth_method"] == "api_key":
        db.record_api_key_usage(
            user["tenant_id"], user["api_key_fingerprint"], allowed
        )

    if not allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Rate limit exceeded",
            headers={"Retry-After": "60"},
        )
    return user


def require_api_permission(permission: str):
    """Rate-limit requests and enforce explicit API-key permissions."""
    async def permission_checker(user: Dict = Depends(check_rate_limit)):
        if user.get("auth_method") == "api_key":
            permissions = user.get("roles", [])
            if permission not in permissions and "admin" not in permissions:
                raise AuthorizationError(f"Permission '{permission}' required")
        return user
    return permission_checker
