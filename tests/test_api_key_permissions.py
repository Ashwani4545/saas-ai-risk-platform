"""Permission enforcement tests for API-key principals."""
from fastapi.testclient import TestClient

from api.main import app
from core import db

client = TestClient(app)


def test_read_only_api_key_cannot_call_prediction_endpoint():
    key = db.create_api_key("tenant_1", permissions=["read"])
    response = client.post("/predict", json={"user_id": 1}, headers={"X-API-Key": key})
    assert response.status_code == 403
    assert "predict" in response.json()["detail"]


def test_predict_only_api_key_cannot_read_customer_features():
    key = db.create_api_key("tenant_1", permissions=["predict"])
    response = client.get("/features/1", headers={"X-API-Key": key})
    assert response.status_code == 403
    assert "read" in response.json()["detail"]


def test_read_permission_allows_tenant_scoped_feature_read():
    key = db.create_api_key("tenant_1", permissions=["read"])
    response = client.get("/features/1", headers={"X-API-Key": key})
    assert response.status_code == 200
