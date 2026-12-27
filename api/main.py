"""Main FastAPI application with full integration"""
from contextlib import asynccontextmanager
import hashlib
import hmac
from html import escape

from fastapi import FastAPI, Depends, Response, HTTPException, Query, Request, Body
from fastapi.responses import HTMLResponse
from starlette.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field, PositiveInt
from typing import Optional, List, Dict, Any, Literal
import re
import time
import numpy as np
from loguru import logger

from ab_testing.ab_engine import choose_model, get_ab_results_path, log_ab_result
from models.risk_model import get_model, train_and_save_models
from feature_store.feature_service import get_feature_store, FEATURE_COLUMNS
from vector_store.faiss_store import get_vector_store
from messaging.kafka_service import get_kafka_producer
from monitoring.metrics import (
    record_prediction,
    record_ab_assignment,
    record_ab_outcome,
    get_metrics,
    get_metrics_content_type,
    record_database_pool_stats,
)
from mlflow_tracking.tracker import get_mlflow_tracker
from rag.explain import explain_prediction, answer_policy_question, explain_fraud_risk
from product_auth.qr_service import generate_serial, generate_qr_svg, verify_product_signature
from product_auth.scan_service import compute_scan_features, apply_location_anomaly_rule
from product_auth.fraud_model import get_fraud_model, FEATURE_COLUMNS as FRAUD_FEATURE_COLUMNS
from core import db
from core.config import CORS_ORIGINS, CORS_ALLOW_CREDENTIALS, ENV, JWT_SECRET_KEY
from auth.security import (
    get_current_user,
    authenticate_user,
    create_access_token,
    generate_api_key,
    require_role,
    require_permission_and_rate_limit,
    rate_limiter,
)

@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("Starting SaaS AI Risk Platform...")
    db.init_db()
    get_feature_store()
    get_mlflow_tracker()
    logger.info("SaaS AI Risk Platform ready!")
    try:
        yield
    finally:
        db.close_postgres_pool()


app = FastAPI(
    title="SaaS AI Risk Platform",
    description="Multi-tenant ML risk prediction platform with A/B testing",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_credentials=CORS_ALLOW_CREDENTIALS,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-API-Key"],
)


@app.middleware("http")
async def add_security_response_headers(request, call_next):
    """Attach baseline browser security headers to every API response."""
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    response.headers.setdefault("X-Permitted-Cross-Domain-Policies", "none")
    if ENV == "production":
        response.headers.setdefault(
            "Strict-Transport-Security", "max-age=31536000; includeSubDomains"
        )
    return response


class PredictRequest(BaseModel):
    user_id: int = Field(ge=1, strict=True)
    # Validate values ourselves so booleans, NaN/Infinity, and unknown feature names are rejected explicitly.
    features: Optional[Dict[str, Any]] = None


class PredictResponse(BaseModel):
    tenant: str
    data: Dict[str, Any]


class LoginRequest(BaseModel):
    username: str
    password: str

class APIKeyCreateRequest(BaseModel):
    permissions: List[str] = Field(default_factory=lambda: ["read", "predict"])
    rate_limit_per_minute: int = Field(default=1000, ge=1, le=100000)
    expires_in_days: int = Field(default=90, ge=1, le=365)


class APIKeyUpdateRequest(BaseModel):
    permissions: Optional[List[str]] = None
    rate_limit_per_minute: Optional[int] = Field(default=None, ge=1, le=100000)



class LoginResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"


class SimilarCustomersRequest(BaseModel):
    customer_id: int = Field(ge=1, strict=True)
    k: int = Field(default=5, ge=1, le=100)


class ABOutcomeRequest(BaseModel):
    user_id: int = Field(ge=1, strict=True)
    model_version: Literal["model_A", "model_B"]
    outcome: Literal["conversion", "bounce", "click", "purchase"]


class ExplainRequest(BaseModel):
    customer_id: int = Field(ge=1)


class PolicyQuestionRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)


class RegisterProductRequest(BaseModel):
    product_name: str = Field(min_length=1, max_length=200)


class ScanRequest(BaseModel):
    serial: str = Field(min_length=1, max_length=128)
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)


class ProductAlertStatusRequest(BaseModel):
    status: str


class ProductAlertNotificationSettingsRequest(BaseModel):
    enabled: bool
    min_severity: str = "high"
    email_recipient: Optional[str] = None


@app.get("/health")
def health():
    """Backward-compatible liveness endpoint."""
    return {"status": "ok", "version": "1.0.0"}


@app.get("/health/live")
def health_live():
    """Liveness probe: the process is running and can serve requests."""
    return {"status": "ok", "version": "1.0.0"}


@app.get("/health/ready")
def health_ready():
    """Readiness probe: required persistent storage is reachable."""
    database = db.check_database_health()
    if database["status"] != "ok":
        raise HTTPException(status_code=503, detail={
            "status": "not_ready",
            "database": database,
        })
    return {
        "status": "ready",
        "version": "1.0.0",
        "database": database,
    }


@app.get("/metrics")
def metrics():
    """Expose application and database pool metrics for Prometheus."""
    try:
        backend = "postgresql" if db._is_postgres() else "sqlite"
        record_database_pool_stats(backend, db.get_connection_pool_stats())
    except Exception:
        # Keep metrics scrape available when the database/pool is degraded.
        logger.warning("Unable to refresh database connection-pool metrics")
    return Response(content=get_metrics(), media_type=get_metrics_content_type())


def _record_auth_audit_safely(tenant_id: str, actor: str, action: str, details=None):
    """Keep authentication/session outcomes stable when audit storage is degraded."""
    try:
        db.record_security_audit_event(tenant_id, actor, action, details=details)
    except Exception:
        logger.exception("Unable to record authentication security audit event: %s", action)


@app.post("/auth/login", response_model=LoginResponse)
async def login(request: LoginRequest, http_request: Request):
    """Authenticate with a per-client-IP attempt limit to slow password guessing."""
    client_host = http_request.client.host if http_request.client else "unknown"
    try:
        allowed = rate_limiter.check_rate_limit(
            f"auth:login:ip:{client_host}", limit=10, window_seconds=300
        )
    except Exception as exc:
        if rate_limiter.backend == "redis":
            raise HTTPException(
                status_code=503,
                detail="Authentication rate limiting service unavailable",
                headers={"Retry-After": "5"},
            ) from exc
        raise
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail="Too many login attempts. Try again later.",
            headers={"Retry-After": "300"},
        )

    # Add a second, account-scoped bucket to slow distributed guessing.
    # HMAC prevents usernames from appearing in Redis keys or being dictionary-reversed.
    normalized_username = request.username.strip().casefold()
    account_digest = hmac.new(
        JWT_SECRET_KEY.encode("utf-8"),
        normalized_username.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()[:32]
    try:
        account_allowed = rate_limiter.check_rate_limit(
            f"auth:login:account:{account_digest}",
            limit=20,
            window_seconds=900,
        )
    except Exception as exc:
        if rate_limiter.backend == "redis":
            raise HTTPException(
                status_code=503,
                detail="Authentication rate limiting service unavailable",
                headers={"Retry-After": "5"},
            ) from exc
        raise
    if not account_allowed:
        raise HTTPException(
            status_code=429,
            detail="Too many login attempts. Try again later.",
            headers={"Retry-After": "900"},
        )

    user = authenticate_user(request.username, request.password)
    if not user:
        # Audit only when the username maps to a tenant. Unknown usernames still
        # receive the exact same response, avoiding a tenant/user enumeration signal.
        try:
            known_user = db.get_user(request.username)
            if known_user:
                _record_auth_audit_safely(
                    known_user["tenant_id"],
                    request.username,
                    "auth.login.failure",
                    {"reason": "invalid_credentials"},
                )
        except Exception:
            logger.exception("Unable to resolve tenant for failed-login audit event")
        raise HTTPException(status_code=401, detail="Invalid credentials")

    token = create_access_token(
        username=request.username, tenant_id=user["tenant_id"], roles=user["roles"]
    )
    _record_auth_audit_safely(user["tenant_id"], request.username, "auth.login.success")
    _record_auth_audit_safely(user["tenant_id"], request.username, "auth.session.created")
    return LoginResponse(access_token=token)


@app.post("/auth/logout")
async def logout(user: Dict = Depends(get_current_user)):
    """Revoke the current persisted JWT session; API keys cannot use this endpoint."""
    session_id = user.get("session_id")
    if not session_id or user.get("auth_method") != "jwt":
        raise HTTPException(
            status_code=400,
            detail="Logout requires a session-tracked bearer token",
        )
    revoked = db.revoke_auth_session(
        session_id, user["username"], user["tenant_id"]
    )
    if not revoked:
        raise HTTPException(status_code=401, detail="Session is no longer active")
    _record_auth_audit_safely(user["tenant_id"], user["username"], "auth.logout")
    return {"status": "logged_out"}



@app.get("/auth/sessions")
async def list_auth_sessions(user: Dict = Depends(get_current_user)):
    """List active sessions belonging only to the authenticated JWT user."""
    if user.get("auth_method") != "jwt":
        raise HTTPException(status_code=400, detail="Session management requires a bearer token")
    sessions = db.list_auth_sessions(user["username"], user["tenant_id"])
    return {"sessions": [
        {**session, "is_current": session["session_id"] == user.get("session_id")}
        for session in sessions
    ]}


@app.delete("/auth/sessions/{session_id}")
async def revoke_auth_session_by_id(session_id: str, user: Dict = Depends(get_current_user)):
    """Revoke one session only when it belongs to the authenticated user and tenant."""
    if user.get("auth_method") != "jwt":
        raise HTTPException(status_code=400, detail="Session management requires a bearer token")
    if not db.revoke_auth_session(session_id, user["username"], user["tenant_id"]):
        raise HTTPException(status_code=404, detail="Active session not found")
    _record_auth_audit_safely(user["tenant_id"], user["username"], "auth.session.revoked")
    return {"status": "revoked"}


@app.post("/auth/sessions/revoke-others")
async def revoke_other_auth_sessions(user: Dict = Depends(get_current_user)):
    """Revoke every other active session while preserving the caller's current session."""
    if user.get("auth_method") != "jwt" or not user.get("session_id"):
        raise HTTPException(status_code=400, detail="Session management requires a session-tracked bearer token")
    count = db.revoke_auth_sessions(user["username"], user["tenant_id"], except_jti=user["session_id"])
    _record_auth_audit_safely(
        user["tenant_id"], user["username"], "auth.sessions.others_revoked",
        {"revoked_count": count},
    )
    return {"status": "revoked", "revoked_count": count}


@app.post("/auth/sessions/revoke-all")
async def revoke_all_auth_sessions(user: Dict = Depends(get_current_user)):
    """Revoke all active sessions, including this bearer token."""
    if user.get("auth_method") != "jwt":
        raise HTTPException(status_code=400, detail="Session management requires a bearer token")
    count = db.revoke_auth_sessions(user["username"], user["tenant_id"])
    _record_auth_audit_safely(
        user["tenant_id"], user["username"], "auth.sessions.all_revoked",
        {"revoked_count": count},
    )
    return {"status": "revoked", "revoked_count": count}

@app.post("/auth/api-key")
async def create_api_key(response: Response, user: Dict = Depends(require_role("admin"))):
    """Generate a new API key for the caller's own tenant (admin only)."""
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    api_key = generate_api_key(user["tenant_id"])
    fingerprint = db._api_key_fingerprint(db._hash_api_key(api_key))
    db.record_security_audit_event(
        user["tenant_id"], user["username"], "api_key.created", fingerprint,
        {"permissions": ["read", "predict"], "rate_limit_per_minute": 1000},
    )
    return {"api_key": api_key, "tenant_id": user["tenant_id"]}


@app.post("/auth/api-keys")
async def create_managed_api_key(
    request: APIKeyCreateRequest,
    response: Response,
    user: Dict = Depends(require_role("admin")),
):
    """Create a tenant-owned key with explicit permissions and requests/minute quota."""
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    allowed_permissions = {"read", "predict", "write", "admin"}
    if not request.permissions or len(set(request.permissions)) != len(request.permissions):
        raise HTTPException(status_code=422, detail="permissions must be a non-empty list without duplicates")
    if not set(request.permissions).issubset(allowed_permissions):
        raise HTTPException(status_code=422, detail="permissions may contain only read, predict, admin")
    api_key = generate_api_key(
        user["tenant_id"], request.permissions,
        rate_limit=request.rate_limit_per_minute,
        expires_in_days=request.expires_in_days,
    )
    fingerprint = db._api_key_fingerprint(db._hash_api_key(api_key))
    db.record_security_audit_event(
        user["tenant_id"], user["username"], "api_key.created", fingerprint,
        {"permissions": request.permissions, "rate_limit_per_minute": request.rate_limit_per_minute, "expires_in_days": request.expires_in_days},
    )
    return {
        "api_key": api_key,
        "tenant_id": user["tenant_id"],
        "permissions": request.permissions,
        "rate_limit_per_minute": request.rate_limit_per_minute,
        "expires_in_days": request.expires_in_days,
        "warning": "Store this key securely; it will not be shown again.",
    }


@app.get("/auth/api-keys")
async def list_tenant_api_keys(user: Dict = Depends(require_role("admin"))):
    """List key metadata for the authenticated tenant; never return key material."""
    return {"tenant_id": user["tenant_id"], "api_keys": db.list_api_keys(user["tenant_id"])}


@app.patch("/auth/api-keys/{fingerprint}")
async def update_tenant_api_key(
    fingerprint: str,
    request: APIKeyUpdateRequest,
    user: Dict = Depends(require_role("admin")),
):
    """Update scopes and/or quota for an active key owned by the authenticated tenant."""
    allowed_permissions = {"read", "predict", "write", "admin"}
    if request.permissions is None and request.rate_limit_per_minute is None:
        raise HTTPException(status_code=422, detail="At least one of permissions or rate_limit_per_minute is required")
    if request.permissions is not None and (
        not request.permissions
        or len(set(request.permissions)) != len(request.permissions)
        or not set(request.permissions).issubset(allowed_permissions)
    ):
        raise HTTPException(status_code=422, detail="permissions must be a non-empty unique list containing only read, predict, write, admin")
    if not db.update_api_key_settings(
        user["tenant_id"], fingerprint,
        permissions=request.permissions,
        rate_limit=request.rate_limit_per_minute,
    ):
        raise HTTPException(status_code=404, detail="Active API key not found")
    details = {}
    if request.permissions is not None:
        details["permissions"] = request.permissions
    if request.rate_limit_per_minute is not None:
        details["rate_limit_per_minute"] = request.rate_limit_per_minute
    db.record_security_audit_event(
        user["tenant_id"], user["username"], "api_key.settings_updated", fingerprint, details
    )
    return {"status": "updated", "fingerprint": fingerprint, **details}


@app.delete("/auth/api-keys/{fingerprint}")
async def revoke_tenant_api_key(fingerprint: str, user: Dict = Depends(require_role("admin"))):
    """Revoke an active key belonging to the authenticated tenant."""
    if not db.revoke_api_key(user["tenant_id"], fingerprint):
        raise HTTPException(status_code=404, detail="Active API key not found")
    db.record_security_audit_event(
        user["tenant_id"], user["username"], "api_key.revoked", fingerprint
    )
    return {"status": "revoked", "fingerprint": fingerprint}


@app.post("/auth/api-keys/{fingerprint}/rotate")
async def rotate_tenant_api_key(
    fingerprint: str,
    response: Response,
    user: Dict = Depends(require_role("admin")),
):
    """Atomically revoke an active key and issue a replacement with the same quota/permissions."""
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    replacement = db.rotate_api_key(user["tenant_id"], fingerprint)
    if replacement is None:
        raise HTTPException(status_code=404, detail="Active API key not found")
    replacement_fingerprint = db._api_key_fingerprint(db._hash_api_key(replacement))
    db.record_security_audit_event(
        user["tenant_id"], user["username"], "api_key.rotated", fingerprint,
        {"replacement_fingerprint": replacement_fingerprint},
    )
    return {
        "status": "rotated",
        "tenant_id": user["tenant_id"],
        "api_key": replacement,
        "warning": "Store this key securely; it will not be shown again.",
    }


@app.get("/auth/audit-events")
async def get_tenant_security_audit_events(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    user: Dict = Depends(require_role("admin")),
):
    """Return security events for the authenticated tenant only."""
    return {
        "tenant_id": user["tenant_id"],
        "events": db.get_security_audit_events(user["tenant_id"], limit, offset),
    }


@app.get("/auth/audit-events/integrity")
async def verify_tenant_security_audit_integrity(
    user: Dict = Depends(require_role("admin")),
):
    """Verify the append-only audit hash chain for the caller's tenant."""
    return {
        "tenant_id": user["tenant_id"],
        **db.verify_security_audit_chain(user["tenant_id"]),
    }


@app.get("/auth/api-keys/usage")
async def get_api_key_usage(
    window_hours: int = Query(default=24, ge=1, le=720),
    limit: int = Query(default=100, ge=1, le=100),
    user: Dict = Depends(require_role("admin")),
):
    """Return API-key usage analytics for the authenticated tenant only."""
    return db.get_api_key_usage_analytics(
        user["tenant_id"], window_hours=window_hours, limit=limit
    )


@app.post("/auth/api-keys/anomalies/evaluate")
async def evaluate_api_key_anomalies(
    window_minutes: int = Query(default=60, ge=5, le=1440),
    limit: int = Query(default=100, ge=1, le=100),
    user: Dict = Depends(require_role("admin")),
):
    """Evaluate recent API-key usage and persist newly detected anomalies."""
    return {
        "tenant_id": user["tenant_id"],
        "created_alerts": db.evaluate_api_key_anomalies(
            user["tenant_id"], window_minutes=window_minutes, limit=limit
        ),
    }


@app.get("/auth/api-keys/anomalies")
async def list_api_key_anomalies(
    status: Optional[str] = Query(default="open", regex="^(open|acknowledged|resolved)$"),
    limit: int = Query(default=100, ge=1, le=200),
    user: Dict = Depends(require_role("admin")),
):
    """List API-key anomaly alerts for the authenticated tenant."""
    return {
        "tenant_id": user["tenant_id"],
        "alerts": db.list_api_key_anomaly_alerts(user["tenant_id"], status=status, limit=limit),
    }


@app.patch("/auth/api-keys/anomalies/{alert_id}")
async def update_api_key_anomaly_status(
    alert_id: str,
    status: str = Query(..., regex="^(acknowledged|resolved)$"),
    user: Dict = Depends(require_role("admin")),
):
    """Acknowledge or resolve an anomaly alert owned by the authenticated tenant."""
    if not db.update_api_key_anomaly_alert_status(user["tenant_id"], alert_id, status):
        raise HTTPException(status_code=404, detail="Open API-key anomaly alert not found")
    db.record_security_audit_event(
        user["tenant_id"], user["username"], "api_key.anomaly_alert_updated", alert_id,
        {"status": status},
    )
    return {"status": status, "alert_id": alert_id}


def _feature_vector_from_request(body: PredictRequest, tenant_id: str) -> np.ndarray:
    feature_store = get_feature_store()
    if body.features:
        defaults = {
            "recency": 10.0,
            "frequency": 5.0,
            "monetary": 1000.0,
            "account_age_days": 180,
            "num_transactions": 20,
            "avg_transaction_amount": 50.0,
            "num_disputes": 0,
            "credit_score": 700.0,
        }
        unknown = set(body.features) - set(FEATURE_COLUMNS)
        if unknown:
            raise HTTPException(
                status_code=422,
                detail=f"Unknown feature names: {', '.join(sorted(unknown))}",
            )

        values = {}
        for name, raw_value in body.features.items():
            if isinstance(raw_value, bool) or not isinstance(raw_value, (int, float)):
                raise HTTPException(
                    status_code=422,
                    detail=f"Feature {name} must be a finite numeric value",
                )
            value = float(raw_value)
            if not np.isfinite(value):
                raise HTTPException(
                    status_code=422,
                    detail=f"Feature {name} must be a finite numeric value",
                )
            values[name] = value

        non_negative = {
            "recency", "frequency", "monetary", "account_age_days",
            "num_transactions", "avg_transaction_amount", "num_disputes",
        }
        for name in non_negative.intersection(values):
            if values[name] < 0:
                raise HTTPException(
                    status_code=422,
                    detail=f"Feature {name} must be greater than or equal to zero",
                )
        if "credit_score" in values and not 300 <= values["credit_score"] <= 850:
            raise HTTPException(
                status_code=422,
                detail="Feature credit_score must be between 300 and 850",
            )

        return np.asarray(
            [values.get(column, defaults[column]) for column in FEATURE_COLUMNS],
            dtype=float,
        )
    return feature_store.get_feature_vector(body.user_id, tenant_id)


@app.post("/predict", response_model=PredictResponse)
async def predict(body: PredictRequest, user: Dict = Depends(require_permission_and_rate_limit("predict"))):
    """Make a risk prediction for a customer. A/B tests model version.
    tenant_id always comes from the authenticated principal, never a header."""
    start_time = time.time()
    tenant_id = user["tenant_id"]

    model_version = choose_model(body.user_id, tenant_id=tenant_id)
    feature_vector = _feature_vector_from_request(body, tenant_id)
    record_ab_assignment(model_version)
    try:
        model = await run_in_threadpool(get_model, model_version, tenant_id=tenant_id)
        result = await run_in_threadpool(model.predict, feature_vector)
    except FileNotFoundError:
        raise HTTPException(status_code=503, detail="A model has not been trained for this tenant. Train a tenant model first.")
    except Exception as exc:
        logger.exception("Tenant model prediction failed")
        raise HTTPException(status_code=503, detail="Tenant model is currently unavailable") from exc

    risk_score, risk_class = result["risk_score"], result["risk_class"]

    latency = time.time() - start_time
    record_prediction(model_version, tenant_id, risk_score, risk_class, latency)
    db.record_prediction(tenant_id, body.user_id, model_version, risk_score, risk_class)

    vector_store = get_vector_store(tenant_id)
    await run_in_threadpool(
        vector_store.add_customer_embedding, body.user_id, feature_vector.astype("float32")
    )

    get_kafka_producer().send_prediction_event(
        tenant_id=tenant_id,
        customer_id=body.user_id,
        model_version=model_version,
        risk_score=risk_score,
        risk_class=risk_class,
    )

    get_mlflow_tracker().log_ab_experiment(
        user_id=body.user_id, model_version=model_version,
        risk_score=risk_score, tenant_id=tenant_id,
    )
    log_ab_result(body.user_id, model_version, "prediction", tenant_id=tenant_id)

    prediction = {
        "model_version": model_version,
        "risk_score": round(risk_score, 4),
        "risk_class": risk_class,
        "risk_label": "high" if risk_class == 1 else "low",
        "latency_ms": round(latency * 1000, 2),
    }
    return PredictResponse(tenant=tenant_id, data=prediction)


@app.post("/predict/batch")
async def predict_batch(user_ids: List[PositiveInt] = Body(min_length=1, max_length=100), user: Dict = Depends(require_permission_and_rate_limit("predict"))):
    results = []
    for user_id in user_ids:
        body = PredictRequest(user_id=user_id)
        result = await predict(body, user)
        results.append(result)
    return {"predictions": results}


@app.post("/similar-customers")
async def find_similar_customers(request: SimilarCustomersRequest, user: Dict = Depends(require_permission_and_rate_limit("predict"))):
    tenant_id = user["tenant_id"]
    feature_store = get_feature_store()
    vector_store = get_vector_store(tenant_id)

    feature_vector = feature_store.get_feature_vector(request.customer_id, tenant_id)
    await run_in_threadpool(
        vector_store.add_customer_embedding, request.customer_id, feature_vector.astype("float32")
    )

    similar = await run_in_threadpool(
        vector_store.search_similar_customers,
        query_embedding=feature_vector.astype("float32"),
        k=request.k,
        exclude_customer_id=request.customer_id,
    )
    return {"customer_id": request.customer_id, "similar_customers": similar}


@app.post("/ab/outcome")
async def record_ab_test_outcome(request: ABOutcomeRequest, user: Dict = Depends(require_permission_and_rate_limit("write"))):
    record_ab_outcome(request.model_version, request.outcome)
    log_ab_result(request.user_id, request.model_version, request.outcome, tenant_id=user["tenant_id"])
    get_kafka_producer().send_ab_result_event(
        tenant_id=user["tenant_id"], user_id=request.user_id,
        model_version=request.model_version, outcome=request.outcome
    )
    return {"status": "recorded"}


@app.get("/ab/stats")
async def get_ab_stats(user: Dict = Depends(require_permission_and_rate_limit("read"))):
    import pandas as pd

    try:
        df = pd.read_csv(get_ab_results_path(user["tenant_id"]), names=["user_id", "model", "outcome"])
        stats = df.groupby("model").agg(
            total=("user_id", "count"),
            conversions=("outcome", lambda x: (x == "conversion").sum()),
        )
        stats["conversion_rate"] = stats["conversions"] / stats["total"]
        return stats.to_dict("index")
    except Exception as e:
        return {"error": str(e), "message": "No A/B data available yet"}


@app.get("/predictions/recent")
async def get_recent_predictions(user: Dict = Depends(require_permission_and_rate_limit("read"))):
    """Recent predictions for the caller's own tenant only."""
    return {"predictions": db.get_predictions_for_tenant(user["tenant_id"], limit=50)}


@app.get("/features/{customer_id}")
async def get_customer_features(customer_id: int, user: Dict = Depends(require_permission_and_rate_limit("read"))):
    feature_store = get_feature_store()
    features = feature_store.get_features(customer_id, user["tenant_id"])
    return {"customer_id": customer_id, "features": features}


@app.post("/explain")
async def explain_customer_risk(request: ExplainRequest, user: Dict = Depends(require_permission_and_rate_limit("predict"))):
    """Natural-language explanation for a customer's risk classification,
    grounded in retrieved underwriting policy (RAG). Works with or without
    an LLM configured - see rag/explain.py for the fallback behavior."""
    tenant_id = user["tenant_id"]
    feature_store = get_feature_store()
    features = feature_store.get_features(request.customer_id, tenant_id)
    feature_vector = feature_store.get_feature_vector(request.customer_id, tenant_id)

    model_version = choose_model(request.customer_id, tenant_id=tenant_id)
    try:
        model = await run_in_threadpool(get_model, model_version, tenant_id=tenant_id)
        prediction = await run_in_threadpool(model.predict, feature_vector)
    except FileNotFoundError:
        raise HTTPException(status_code=503, detail="A model has not been trained for this tenant. Train a tenant model first.")
    except Exception as exc:
        logger.exception("Tenant model explanation prediction failed")
        raise HTTPException(status_code=503, detail="Tenant model is currently unavailable") from exc

    result = await explain_prediction(prediction["risk_class"], prediction["risk_score"], features)

    return {
        "customer_id": request.customer_id,
        "risk_score": round(prediction["risk_score"], 4),
        "risk_class": prediction["risk_class"],
        "model_version": model_version,
        **result,
    }


@app.post("/policy/ask")
async def ask_policy_question(request: PolicyQuestionRequest, user: Dict = Depends(require_permission_and_rate_limit("predict"))):
    """General RAG Q&A over the underwriting policy knowledge base - no
    customer data involved, so it's not tenant-scoped beyond requiring auth."""
    return await answer_policy_question(request.question)


# --- Product authenticity domain --------------------------------------------
# Shares this platform's auth, tenant isolation, persistence, and RAG
# explanation pattern with the credit-risk domain above - a second
# application of the same infrastructure rather than a separate project.


@app.post("/products/register")
async def register_product(request: RegisterProductRequest, user: Dict = Depends(require_permission_and_rate_limit("write"))):
    tenant_id = user["tenant_id"]
    serial = generate_serial()
    product = db.create_product(serial, tenant_id, request.product_name)
    qr_svg = generate_qr_svg(serial, tenant_id)
    return {"product": product, "qr_svg": qr_svg}


@app.get("/verify/{tenant_id}/{serial}", response_class=HTMLResponse)
async def verify_product_publicly(tenant_id: str, serial: str, sig: Optional[str] = None):
    """Public verification page; both registration and issuer signature are required."""
    if not verify_product_signature(serial, tenant_id, sig or ""):
        return HTMLResponse(
            "<!doctype html><html><head><meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
            "<title>Invalid product code</title></head><body><main><h1>Invalid product code</h1>"
            "<p>The product code signature is missing or invalid. Do not rely on this label.</p></main></body></html>",
            status_code=404,
        )

    product = db.get_product(serial, tenant_id)
    if not product or product["tenant_id"] != tenant_id:
        return HTMLResponse(
            "<!doctype html><html><head><meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
            "<title>Product not verified</title></head><body><main><h1>Product not verified</h1>"
            "<p>This serial number is not registered as an authentic product.</p></main></body></html>",
            status_code=404,
        )

    product_name = escape(str(product["product_name"]))
    safe_serial = escape(serial)
    return HTMLResponse(
        "<!doctype html><html><head><meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
        "<title>Product verification</title></head><body><main><h1>Product registered</h1>"
        f"<p><strong>Product:</strong> {product_name}</p>"
        f"<p><strong>Serial:</strong> {safe_serial}</p>"
        "<p>This serial is registered in the manufacturer's verification system. "
        "This page alone cannot prove that the physical item or QR label has not been cloned.</p>"
        "</main></body></html>"
    )


@app.post("/scan")
async def scan_product(request: ScanRequest, user: Dict = Depends(require_permission_and_rate_limit("write"))):
    """Record a scan and return a fraud-risk assessment, grounded in
    authenticity policy via the same RAG explainer used for credit risk."""
    tenant_id = user["tenant_id"]
    product = db.get_product(request.serial, tenant_id)

    if not product or product["tenant_id"] != tenant_id:
        # Unregistered (or wrong-tenant) serials become durable tenant alerts.
        alert = db.create_product_scan_alert(
            tenant_id=tenant_id,
            serial=request.serial,
            alert_type="unregistered_serial",
            severity="critical",
            risk_score=1.0,
            message="A scan used a serial that is not registered to this tenant.",
            details={"verified": False, "reason": "unregistered_or_wrong_tenant_serial"},
        )
        return {
            "serial": request.serial,
            "verified": False,
            "risk_score": 1.0,
            "risk_class": 1,
            "alert": alert,
            "explanation": "This serial number is not registered to this tenant. Unrecognized or mismatched serials are treated as unverified by policy.",
            "sources": [],
        }

    db.record_scan(request.serial, tenant_id, request.latitude, request.longitude)
    features = compute_scan_features(request.serial, tenant_id)
    feature_vector = np.array([features[col] for col in FRAUD_FEATURE_COLUMNS])

    model = get_fraud_model()
    prediction = model.predict(feature_vector)
    risk_assessment = apply_location_anomaly_rule(
        prediction["risk_score"], prediction["risk_class"], features
    )

    explanation = await explain_fraud_risk(
        risk_assessment["risk_class"], risk_assessment["risk_score"], features
    )

    get_kafka_producer().send_prediction_event(
        tenant_id=tenant_id,
        customer_id=hash(request.serial) % 1_000_000,  # scan events aren't customer-keyed; reuse the same event shape
        model_version="fraud_model",
        risk_score=prediction["risk_score"],
        risk_class=prediction["risk_class"],
    )

    alert = None
    if risk_assessment["risk_class"] == 1 or risk_assessment["risk_score"] >= 0.8:
        alert_type = (
            "impossible_travel"
            if risk_assessment["location_anomaly_detected"]
            else "high_scan_risk"
        )
        severity = (
            "critical"
            if risk_assessment["location_anomaly_detected"] or risk_assessment["risk_score"] >= 0.95
            else "high"
        )
        alert = db.create_product_scan_alert(
            tenant_id=tenant_id,
            serial=request.serial,
            alert_type=alert_type,
            severity=severity,
            risk_score=risk_assessment["risk_score"],
            message=(
                "Consecutive scans imply physically implausible travel."
                if alert_type == "impossible_travel"
                else "The scan risk assessment exceeded the alert threshold."
            ),
            details={
                "features": features,
                "location_anomaly_detected": risk_assessment["location_anomaly_detected"],
                "risk_override_applied": risk_assessment["risk_override_applied"],
            },
        )

    return {
        "serial": request.serial,
        "verified": True,
        "product_name": product["product_name"],
        "risk_score": round(risk_assessment["risk_score"], 4),
        "risk_class": risk_assessment["risk_class"],
        "location_anomaly_detected": risk_assessment["location_anomaly_detected"],
        "risk_override_applied": risk_assessment["risk_override_applied"],
        "alert": alert,
        "features": features,
        **explanation,
    }


@app.get("/products/{serial}/history")
async def get_product_scan_history(serial: str, user: Dict = Depends(require_permission_and_rate_limit("read"))):
    tenant_id = user["tenant_id"]
    product = db.get_product(serial, tenant_id)
    if not product or product["tenant_id"] != tenant_id:
        raise HTTPException(status_code=404, detail="Product not found for this tenant")
    return {"serial": serial, "product_name": product["product_name"], "history": db.get_scan_history(serial, tenant_id)}


@app.get("/products/scan-analytics")
async def get_tenant_scan_analytics(
    window_hours: int = Query(default=24, ge=1, le=720),
    limit: int = Query(default=20, ge=1, le=100),
    user: Dict = Depends(require_permission_and_rate_limit("read")),
):
    """Return scan activity for the authenticated tenant only."""
    return db.get_scan_analytics(user["tenant_id"], window_hours=window_hours, limit=limit)


@app.get("/products/alerts")
async def list_product_alerts(
    status: Optional[str] = Query(default=None, pattern="^(open|acknowledged|resolved)$"),
    limit: int = Query(default=50, ge=1, le=100),
    user: Dict = Depends(require_permission_and_rate_limit("read")),
):
    """List persistent fraud alerts belonging to the authenticated tenant."""
    return {
        "alerts": db.get_product_scan_alerts(
            user["tenant_id"], status=status, limit=limit
        )
    }


@app.patch("/products/alerts/{alert_id}")
async def update_product_alert_status(
    alert_id: int,
    request: ProductAlertStatusRequest,
    user: Dict = Depends(require_permission_and_rate_limit("write")),
):
    """Acknowledge or resolve an alert without crossing tenant boundaries."""
    if request.status not in {"acknowledged", "resolved"}:
        raise HTTPException(
            status_code=422, detail="status must be acknowledged or resolved"
        )
    alert = db.update_product_scan_alert_status(
        user["tenant_id"], alert_id, request.status
    )
    if alert is None:
        raise HTTPException(status_code=404, detail="Alert not found for this tenant")
    return {"alert": alert}


@app.get("/products/notification-settings")
async def get_product_alert_notification_settings(user: Dict = Depends(require_permission_and_rate_limit("read"))):
    """Return notification preferences for the authenticated tenant."""
    return db.get_product_alert_notification_settings(user["tenant_id"])


@app.patch("/products/notification-settings")
async def update_product_alert_notification_settings(
    request: ProductAlertNotificationSettingsRequest,
    user: Dict = Depends(require_permission_and_rate_limit("write")),
):
    """Update tenant notification preferences; tenant ID is never client supplied."""
    if request.min_severity not in {"high", "critical"}:
        raise HTTPException(status_code=422, detail="min_severity must be high or critical")
    if request.email_recipient is not None and not re.fullmatch(
        r"[^@\s]+@[^@\s]+\.[^@\s]+", request.email_recipient
    ):
        raise HTTPException(status_code=422, detail="email_recipient must be a valid email address")
    return db.update_product_alert_notification_settings(
        user["tenant_id"], request.enabled, request.min_severity,
        request.email_recipient,
    )


@app.get("/products/notifications")
async def list_product_alert_notifications(
    status: Optional[str] = Query(default=None, pattern="^(pending|processing|sent|failed)$"),
    limit: int = Query(default=50, ge=1, le=100),
    user: Dict = Depends(require_permission_and_rate_limit("read")),
):
    """Inspect queued notification events for the authenticated tenant."""
    return {
        "notifications": db.get_product_alert_notification_outbox(
            user["tenant_id"], status=status, limit=limit
        )
    }


@app.get("/products/notifications/{notification_id}/attempts")
async def list_product_alert_notification_attempts(
    notification_id: int,
    user: Dict = Depends(require_permission_and_rate_limit("read")),
):
    """List delivery attempts only when the outbox event belongs to this tenant."""
    attempts = db.get_product_alert_notification_attempts(
        user["tenant_id"], notification_id
    )
    if attempts is None:
        raise HTTPException(status_code=404, detail="Notification not found for this tenant")
    return {"attempts": attempts}


@app.post("/models/train")
async def train_models(user: Dict = Depends(require_role("admin"))):
    """Train only on the authenticated administrator tenant data."""
    tenant_id = user["tenant_id"]
    try:
        metrics_out = train_and_save_models(tenant_id=tenant_id)
        return {"status": "Tenant-isolated models trained successfully", "tenant_id": tenant_id, "metrics": metrics_out}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

