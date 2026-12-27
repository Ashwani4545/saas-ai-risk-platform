"""Tests for the API endpoints"""
import json

from fastapi.testclient import TestClient

import pytest

from api.main import app

client = TestClient(app)

TENANT_1_KEY = "demo-api-key-tenant1"
TENANT_2_KEY = "demo-api-key-tenant2"


def auth_headers(api_key=TENANT_1_KEY):
    return {"X-API-Key": api_key}


class TestHealthEndpoint:
    def test_health_check(self):
        response = client.get("/health")
        assert response.status_code == 200
        assert response.json()["status"] == "ok"

    def test_liveness_endpoint_does_not_depend_on_database(self, monkeypatch):
        import api.main as api_module

        def database_unavailable():
            raise AssertionError("liveness must not query the database")

        monkeypatch.setattr(api_module.db, "check_database_health", database_unavailable)
        response = client.get("/health/live")
        assert response.status_code == 200
        assert response.json()["status"] == "ok"

    def test_readiness_endpoint_reports_database(self):
        response = client.get("/health/ready")
        assert response.status_code == 200
        assert response.json()["status"] == "ready"
        assert response.json()["database"]["status"] == "ok"

    def test_readiness_returns_503_when_database_is_unavailable(self, monkeypatch):
        import api.main as api_module

        monkeypatch.setattr(
            api_module.db,
            "check_database_health",
            lambda: {"status": "unavailable", "backend": "sqlite"},
        )
        response = client.get("/health/ready")
        assert response.status_code == 503
        assert response.json()["detail"]["status"] == "not_ready"


class TestAuthIsRequired:
    """The old repo let X-Tenant-ID header alone stand in as identity;
    these confirm that no longer works."""

    def test_predict_without_auth_is_rejected(self):
        response = client.post("/predict", json={"user_id": 1}, headers={"X-Tenant-ID": "whatever-i-want"})
        assert response.status_code == 401

    def test_client_tenant_header_cannot_override_authenticated_tenant(self):
        response = client.post(
            "/predict",
            json={"user_id": 1},
            headers={**auth_headers(TENANT_1_KEY), "X-Tenant-ID": "tenant_2"},
        )
        assert response.status_code == 200
        assert response.json()["tenant"] == "tenant_1"

    def test_features_without_auth_is_rejected(self):
        response = client.get("/features/1")
        assert response.status_code == 401

    def test_invalid_api_key_rejected(self):
        response = client.post("/predict", json={"user_id": 1}, headers=auth_headers("not-a-real-key"))
        assert response.status_code == 401


class TestPredictEndpoint:
    def test_predict_basic(self):
        response = client.post("/predict", json={"user_id": 1}, headers=auth_headers())
        assert response.status_code == 200
        data = response.json()
        assert data["tenant"] == "tenant_1"
        assert "model_version" in data["data"]
        assert 0 <= data["data"]["risk_score"] <= 1
        assert data["data"]["risk_class"] in (0, 1)

    def test_predict_with_features(self):
        response = client.post(
            "/predict",
            json={"user_id": 2, "features": {"recency": 5.0, "frequency": 10.0, "monetary": 500.0, "credit_score": 750.0}},
            headers=auth_headers(),
        )
        assert response.status_code == 200
        assert 0 <= response.json()["data"]["risk_score"] <= 1

    def test_predict_rejects_boolean_customer_id(self):
        response = client.post(
            "/predict",
            json={"user_id": True},
            headers=auth_headers(),
        )
        assert response.status_code == 422

    def test_predict_rejects_unknown_feature_names(self):
        response = client.post(
            "/predict",
            json={"user_id": 3, "features": {"recency": 5, "unexpected": 1}},
            headers=auth_headers(),
        )
        assert response.status_code == 422
        assert "Unknown feature names" in response.json()["detail"]

    def test_predict_rejects_non_finite_feature_values(self):
        for value in [float("nan"), float("inf"), float("-inf")]:
            response = client.post(
                "/predict",
                content=json.dumps({"user_id": 3, "features": {"recency": value}}),
                headers={**auth_headers(), "Content-Type": "application/json"},
            )
            assert response.status_code == 422

    def test_predict_rejects_negative_feature_values(self):
        response = client.post(
            "/predict",
            json={"user_id": 3, "features": {"num_disputes": -1}},
            headers=auth_headers(),
        )
        assert response.status_code == 422

    def test_predict_rejects_out_of_range_credit_score(self):
        response = client.post(
            "/predict",
            json={"user_id": 3, "features": {"credit_score": 999}},
            headers=auth_headers(),
        )
        assert response.status_code == 422

    def test_predict_rejects_boolean_feature_values(self):
        response = client.post(
            "/predict",
            json={"user_id": 3, "features": {"frequency": True}},
            headers=auth_headers(),
        )
        assert response.status_code == 422

    def test_predict_deterministic_ab(self):
        versions = set()
        for _ in range(3):
            response = client.post("/predict", json={"user_id": 42}, headers=auth_headers())
            versions.add(response.json()["data"]["model_version"])
        assert len(versions) == 1

    def test_predict_ab_distribution(self):
        models = set()
        for user_id in range(1, 60):
            response = client.post("/predict", json={"user_id": user_id}, headers=auth_headers())
            models.add(response.json()["data"]["model_version"])
        assert "model_A" in models
        assert "model_B" in models

    def test_tenant_cannot_read_another_tenants_predictions(self):
        client.post("/predict", json={"user_id": 777}, headers=auth_headers(TENANT_1_KEY))

        own = client.get("/predictions/recent", headers=auth_headers(TENANT_1_KEY)).json()["predictions"]
        other = client.get("/predictions/recent", headers=auth_headers(TENANT_2_KEY)).json()["predictions"]

        assert any(p["customer_id"] == 777 for p in own)
        assert not any(p["customer_id"] == 777 and p["tenant_id"] == "tenant_1" for p in other)


class TestRequestValidation:
    def test_batch_prediction_rejects_empty_or_oversized_batches(self):
        assert client.post("/predict/batch", json=[], headers=auth_headers()).status_code == 422
        assert client.post("/predict/batch", json=list(range(1, 102)), headers=auth_headers()).status_code == 422

    def test_batch_prediction_rejects_non_positive_customer_ids(self):
        response = client.post("/predict/batch", json=[1, 0], headers=auth_headers())
        assert response.status_code == 422

    @pytest.mark.parametrize(
        "features",
        [
            {"unexpected_feature": 1.0},
            {"recency": float("nan")},
            {"frequency": float("inf")},
            {"monetary": -1.0},
            {"credit_score": 900.0},
            {"num_disputes": True},
            {"frequency": "five"},
        ],
    )
    def test_predict_rejects_invalid_caller_supplied_features(self, features):
        response = client.post(
            "/predict",
            content=json.dumps({"user_id": 1, "features": features}),
            headers={**auth_headers(), "Content-Type": "application/json"},
        )
        assert response.status_code == 422

    def test_predict_rejects_boolean_customer_id(self):
        response = client.post(
            "/predict",
            json={"user_id": True},
            headers=auth_headers(),
        )
        assert response.status_code == 422

    def test_scan_rejects_out_of_range_coordinates(self):
        response = client.post(
            "/scan",
            json={"serial": "sample-serial", "latitude": 91, "longitude": 0},
            headers=auth_headers(),
        )
        assert response.status_code == 422

    def test_ab_outcome_rejects_unbounded_metric_labels(self):
        response = client.post(
            "/ab/outcome",
            json={"user_id": 1, "model_version": "attacker-controlled", "outcome": "unbounded-value"},
            headers=auth_headers(),
        )
        assert response.status_code == 422


class TestCORSPolicy:
    def test_preflight_uses_development_origin_policy(self):
        response = client.options(
            "/health",
            headers={
                "Origin": "http://localhost:5173",
                "Access-Control-Request-Method": "GET",
                "Access-Control-Request-Headers": "content-type",
            },
        )
        assert response.status_code == 200
        assert response.headers.get("access-control-allow-origin") == "*"
        assert response.headers.get("access-control-allow-credentials") != "true"


class TestMetricsEndpoint:
    def test_metrics_endpoint(self):
        response = client.get("/metrics")
        assert response.status_code == 200
        assert "risk_platform" in response.text


    def test_metrics_endpoint_exports_postgres_pool_statistics(self, monkeypatch):
        import api.main as api_module

        monkeypatch.setattr(api_module.db, "_is_postgres", lambda: True)
        monkeypatch.setattr(
            api_module.db,
            "get_connection_pool_stats",
            lambda: {"size": 8, "available": 3, "waiting": 2, "max_size": 10},
        )

        response = client.get("/metrics")

        assert response.status_code == 200
        assert 'risk_platform_db_pool_size{backend="postgresql"} 8.0' in response.text
        assert 'risk_platform_db_pool_available{backend="postgresql"} 3.0' in response.text
        assert 'risk_platform_db_pool_waiting{backend="postgresql"} 2.0' in response.text
        assert 'risk_platform_db_pool_max_size{backend="postgresql"} 10.0' in response.text

    def test_metrics_endpoint_remains_available_when_pool_stats_fail(self, monkeypatch):
        import api.main as api_module

        def unavailable():
            raise RuntimeError("pool unavailable")

        monkeypatch.setattr(api_module.db, "get_connection_pool_stats", unavailable)

        response = client.get("/metrics")

        assert response.status_code == 200
        assert "risk_platform" in response.text


class TestAuthEndpoints:
    def test_login_success(self):
        response = client.post("/auth/login", json={"username": "admin", "password": "admin123"})
        assert response.status_code == 200
        assert "access_token" in response.json()

    def test_login_invalid_credentials(self):
        response = client.post("/auth/login", json={"username": "admin", "password": "wrongpassword"})
        assert response.status_code == 401

    def test_authenticated_request_with_jwt(self):
        token = client.post("/auth/login", json={"username": "admin", "password": "admin123"}).json()["access_token"]
        response = client.get("/ab/stats", headers={"Authorization": f"Bearer {token}"})
        assert response.status_code == 200


class TestFeaturesEndpoint:
    def test_get_customer_features(self):
        response = client.get("/features/1", headers=auth_headers())
        assert response.status_code == 200
        data = response.json()
        assert "recency" in data["features"]
        assert "frequency" in data["features"]
        assert "monetary" in data["features"]


class TestSimilarCustomersEndpoint:
    def test_find_similar_customers(self):
        for user_id in range(1, 10):
            client.post("/predict", json={"user_id": user_id}, headers=auth_headers())

        response = client.post("/similar-customers", json={"customer_id": 1, "k": 3}, headers=auth_headers())
        assert response.status_code == 200
        assert "similar_customers" in response.json()


class TestModelTrainingAuthorization:
    def test_tenant_admin_cannot_trigger_shared_cross_tenant_training(self):
        token = client.post(
            "/auth/login",
            json={"username": "admin", "password": "admin123"},
        ).json()["access_token"]
        response = client.post(
            "/models/train",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert response.status_code == 400
        assert "at least 10 tenant training rows" in response.json()["detail"].lower()

    def test_unauthenticated_training_request_is_rejected(self):
        response = client.post("/models/train")
        assert response.status_code == 401


class TestTenantModelAvailability:
    def test_prediction_fails_closed_when_tenant_model_is_missing(self, monkeypatch):
        import api.main as api_module

        def missing_model(*args, **kwargs):
            raise FileNotFoundError("tenant artifact missing")

        monkeypatch.setattr(api_module, "get_model", missing_model)
        response = client.post("/predict", json={"user_id": 1}, headers=auth_headers())
        assert response.status_code == 503
        assert "not been trained for this tenant" in response.json()["detail"]
