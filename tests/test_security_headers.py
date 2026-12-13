"""Regression tests for baseline browser security response headers."""
from fastapi.testclient import TestClient

from api.main import app

client = TestClient(app)


def test_health_response_includes_baseline_security_headers():
    response = client.get("/health")

    assert response.status_code == 200
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["referrer-policy"] == "strict-origin-when-cross-origin"
    assert response.headers["permissions-policy"] == "camera=(), microphone=(), geolocation=()"
    assert response.headers["x-permitted-cross-domain-policies"] == "none"


def test_production_response_includes_hsts(monkeypatch):
    import api.main as api_module

    monkeypatch.setattr(api_module, "ENV", "production")

    response = client.get("/health")

    assert response.status_code == 200
    assert response.headers["strict-transport-security"] == "max-age=31536000; includeSubDomains"


def test_non_production_response_does_not_enable_hsts():
    response = client.get("/health")

    assert response.status_code == 200
    assert "strict-transport-security" not in response.headers
