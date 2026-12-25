"""Tenant isolation tests for MLflow experiment tracking."""
from unittest.mock import MagicMock

import pytest

import mlflow_tracking.tracker as tracker_module
from mlflow_tracking.tracker import MLflowTracker


def test_ab_experiment_records_authenticated_tenant(monkeypatch):
    tracker = MLflowTracker()
    monkeypatch.setattr(tracker, "_initialize", lambda: setattr(tracker, "_initialized", True))
    run_context = MagicMock()
    monkeypatch.setattr(tracker_module.mlflow, "start_run", MagicMock(return_value=run_context))
    log_params = MagicMock()
    log_metrics = MagicMock()
    set_tag = MagicMock()
    monkeypatch.setattr(tracker_module.mlflow, "log_params", log_params)
    monkeypatch.setattr(tracker_module.mlflow, "log_metrics", log_metrics)
    monkeypatch.setattr(tracker_module.mlflow, "set_tag", set_tag)

    tracker.log_ab_experiment(
        user_id=12,
        model_version="model_A",
        risk_score=0.72,
        tenant_id="tenant_blue",
        outcome="conversion",
    )

    tracker_module.mlflow.start_run.assert_called_once_with(
        run_name="ab_test_tenant_blue_model_A",
        nested=True,
        tags={"tenant_id": "tenant_blue"},
    )
    log_params.assert_called_once_with({
        "user_id": "12",
        "model_version": "model_A",
        "tenant_id": "tenant_blue",
    })
    log_metrics.assert_called_once_with({"risk_score": 0.72})
    set_tag.assert_called_once_with("outcome", "conversion")


def test_ab_experiment_rejects_invalid_tenant_before_logging(monkeypatch):
    tracker = MLflowTracker()
    initialize = MagicMock()
    monkeypatch.setattr(tracker, "_initialize", initialize)

    with pytest.raises(ValueError, match="tenant_id"):
        tracker.log_ab_experiment(
            user_id=12,
            model_version="model_A",
            risk_score=0.72,
            tenant_id="../other-tenant",
        )

    initialize.assert_not_called()
