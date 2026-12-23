"""Centralized configuration loaded from environment variables."""
import os
import secrets
import warnings

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

ENV = os.getenv("APP_ENV", "development").strip().lower()

# JWT secret: required in production, auto-generated (with a loud warning) in dev
# so the app never silently ships with a hardcoded, guessable secret.
_JWT_SECRET_KEY = os.getenv("JWT_SECRET_KEY")
if not _JWT_SECRET_KEY:
    if ENV == "production":
        raise RuntimeError(
            "JWT_SECRET_KEY environment variable must be set in production. "
            "Generate one with: python -c \"import secrets; print(secrets.token_urlsafe(32))\""
        )
    _JWT_SECRET_KEY = secrets.token_urlsafe(32)
    warnings.warn(
        "JWT_SECRET_KEY not set - using a random secret for this process only. "
        "Tokens will not survive a restart. Set JWT_SECRET_KEY in .env for real use.",
        stacklevel=2,
    )

if ENV == "production" and len(_JWT_SECRET_KEY) < 32:
    raise RuntimeError("JWT_SECRET_KEY must contain at least 32 characters in production.")

JWT_SECRET_KEY = _JWT_SECRET_KEY
JWT_ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = int(os.getenv("ACCESS_TOKEN_EXPIRE_MINUTES", "30"))
if not 1 <= ACCESS_TOKEN_EXPIRE_MINUTES <= 1440:
    raise RuntimeError("ACCESS_TOKEN_EXPIRE_MINUTES must be between 1 and 1440.")

# Set DATABASE_URL for PostgreSQL deployments; unset keeps local SQLite.
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
if DATABASE_URL and not DATABASE_URL.startswith(("postgresql://", "postgres://")):
    raise RuntimeError("DATABASE_URL must use postgresql:// or postgres://")
DATABASE_PATH = os.getenv("DATABASE_PATH", "data/app.db")

KAFKA_BOOTSTRAP_SERVERS = os.getenv("KAFKA_BOOTSTRAP_SERVERS", "localhost:9092").split(",")
KAFKA_ENABLED = os.getenv("KAFKA_ENABLED", "true").lower() == "true"
KAFKA_CONNECT_TIMEOUT_SECONDS = float(os.getenv("KAFKA_CONNECT_TIMEOUT_SECONDS", "2"))

MLFLOW_TRACKING_URI = os.getenv("MLFLOW_TRACKING_URI", "sqlite:///mlflow.db")

# Seed a demo tenant/user only when explicitly enabled - keeps prod DBs clean.
SEED_DEMO_DATA = os.getenv("SEED_DEMO_DATA", "false" if ENV == "production" else "true").lower() == "true"
if ENV == "production" and SEED_DEMO_DATA:
    raise RuntimeError(
        "SEED_DEMO_DATA cannot be enabled in production because it creates known demo accounts and API keys."
    )

# Public origin embedded in product QR codes. Configure the HTTPS domain in production.
PUBLIC_VERIFICATION_BASE_URL = os.getenv("PUBLIC_VERIFICATION_BASE_URL", "http://localhost:8000").rstrip("/")
if ENV == "production" and not PUBLIC_VERIFICATION_BASE_URL.startswith("https://"):
    raise RuntimeError("PUBLIC_VERIFICATION_BASE_URL must use HTTPS in production.")

# Separate HMAC key for product QR signatures. Never reuse the JWT signing key.
_PRODUCT_QR_SIGNING_KEY = os.getenv("PRODUCT_QR_SIGNING_KEY")
if not _PRODUCT_QR_SIGNING_KEY:
    if ENV == "production":
        raise RuntimeError(
            "PRODUCT_QR_SIGNING_KEY must be set in production. Generate one with: "
            "python -c \"import secrets; print(secrets.token_urlsafe(48))\""
        )
    _PRODUCT_QR_SIGNING_KEY = "development-only-product-qr-key-change-before-deploy"
    warnings.warn(
        "Using the development-only PRODUCT_QR_SIGNING_KEY. Set a unique secret before deployment.",
        stacklevel=2,
    )
if ENV == "production" and len(_PRODUCT_QR_SIGNING_KEY) < 32:
    raise RuntimeError("PRODUCT_QR_SIGNING_KEY must contain at least 32 characters in production.")
PRODUCT_QR_SIGNING_KEY = _PRODUCT_QR_SIGNING_KEY

# Optional GenAI explanation feature (rag/). If no API key is set, the
# /explain and /policy/ask endpoints still work using retrieval alone (see
# rag/explain.py) - they just skip the generative step. This mirrors the
# Kafka design: an unconfigured or unreachable external dependency degrades
# gracefully instead of failing the request.
LLM_PROVIDER = os.getenv("LLM_PROVIDER", "anthropic" if os.getenv("ANTHROPIC_API_KEY") else "none")
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")
LLM_MODEL = os.getenv("LLM_MODEL", "claude-sonnet-4-6")
LLM_TIMEOUT_SECONDS = float(os.getenv("LLM_TIMEOUT_SECONDS", "8"))


# Suppress repeated matching alerts for a short window while counting occurrences.
PRODUCT_ALERT_DEDUP_WINDOW_MINUTES = int(
    os.getenv("PRODUCT_ALERT_DEDUP_WINDOW_MINUTES", "30")
)
if not 0 <= PRODUCT_ALERT_DEDUP_WINDOW_MINUTES <= 1440:
    raise RuntimeError("PRODUCT_ALERT_DEDUP_WINDOW_MINUTES must be between 0 and 1440")


# SMTP delivery is optional and configured by the operator, never by tenants.
SMTP_HOST = os.getenv("SMTP_HOST", "")
SMTP_PORT = int(os.getenv("SMTP_PORT", "587"))
SMTP_USERNAME = os.getenv("SMTP_USERNAME", "")
SMTP_PASSWORD = os.getenv("SMTP_PASSWORD", "")
SMTP_FROM_EMAIL = os.getenv("SMTP_FROM_EMAIL", "")
SMTP_USE_TLS = os.getenv("SMTP_USE_TLS", "true").lower() == "true"
SMTP_TIMEOUT_SECONDS = float(os.getenv("SMTP_TIMEOUT_SECONDS", "10"))

# Rate limiting: memory is convenient for local single-process development;
# Redis is required for consistent quotas across multiple API instances.
RATE_LIMIT_BACKEND = os.getenv("RATE_LIMIT_BACKEND", "memory").strip().lower()
if RATE_LIMIT_BACKEND not in {"memory", "redis"}:
    raise RuntimeError("RATE_LIMIT_BACKEND must be 'memory' or 'redis'")
REDIS_URL = os.getenv("REDIS_URL", "")
if RATE_LIMIT_BACKEND == "redis" and not REDIS_URL:
    raise RuntimeError("REDIS_URL is required when RATE_LIMIT_BACKEND=redis")


# Browser CORS policy. Production must use explicit HTTPS origins.
ENVIRONMENT = os.getenv("APP_ENV", "development").strip().lower()
CORS_ORIGINS = [origin.strip() for origin in os.getenv("CORS_ORIGINS", "*" if ENVIRONMENT != "production" else "").split(",") if origin.strip()]
if not CORS_ORIGINS:
    raise RuntimeError("CORS_ORIGINS must contain at least one allowed origin")
CORS_ALLOW_CREDENTIALS = os.getenv("CORS_ALLOW_CREDENTIALS", "false").strip().lower() == "true"
if "*" in CORS_ORIGINS and CORS_ALLOW_CREDENTIALS:
    raise RuntimeError("CORS_ALLOW_CREDENTIALS cannot be true when CORS_ORIGINS contains *")
if ENVIRONMENT == "production":
    if "*" in CORS_ORIGINS:
        raise RuntimeError("CORS_ORIGINS must list explicit origins in production; wildcard is not allowed")
    if any(not origin.startswith("https://") for origin in CORS_ORIGINS):
        raise RuntimeError("Production CORS_ORIGINS must contain HTTPS origins only")
