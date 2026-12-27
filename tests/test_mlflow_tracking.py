"""Tenant isolation tests for MLflow experiment tracking."""
from types import SimpleNamespace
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



def test_get_best_model_always_filters_by_validated_tenant(monkeypatch):
    tracker = MLflowTracker()
    monkeypatch.setattr(tracker, "_initialize", lambda: setattr(tracker, "_initialized", True))
    expected = MagicMock()
    expected.__len__.return_value = 1
    expected.iloc.__getitem__.return_value = {"run_id": "tenant-run"}
    search = MagicMock(return_value=expected)
    monkeypatch.setattr(tracker_module.mlflow, "search_runs", search)

    result = tracker.get_best_model(tenant_id="tenant_blue", metric="accuracy")

    assert result == "tenant-run"
    search.assert_called_once_with(
        experiment_names=[tracker.experiment_name],
        filter_string="tags.tenant_id = 'tenant_blue'",
        order_by=["metrics.accuracy DESC"],
        max_results=1,
    )


def test_get_best_model_rejects_missing_or_invalid_tenant_and_metric(monkeypatch):
    tracker = MLflowTracker()
    initialize = MagicMock()
    monkeypatch.setattr(tracker, "_initialize", initialize)

    with pytest.raises(TypeError):
        tracker.get_best_model()
    with pytest.raises(ValueError, match="tenant_id"):
        tracker.get_best_model(tenant_id="../other-tenant")
    with pytest.raises(ValueError, match="metric"):
        tracker.get_best_model(tenant_id="tenant_blue", metric="accuracy DESC")

    initialize.assert_not_called()



def test_log_model_uses_tenant_specific_registry_name(monkeypatch):
    tracker = MLflowTracker()
    monkeypatch.setattr(tracker, "_initialize", lambda: setattr(tracker, "_initialized", True))
    logged = MagicMock()
    monkeypatch.setattr(tracker_module, "mlflow", SimpleNamespace(sklearn=SimpleNamespace(log_model=logged)))
    model = object()

    tracker.log_model(model, "risk_model", tenant_id="tenant_blue")

    logged.assert_called_once_with(
        model,
        "risk_model",
        signature=None,
        registered_model_name="tenant_blue__risk_model",
    )


def test_log_model_rejects_invalid_tenant_before_initializing(monkeypatch):
    tracker = MLflowTracker()
    initialize = MagicMock()
    monkeypatch.setattr(tracker, "_initialize", initialize)

    with pytest.raises(ValueError, match="tenant_id"):
        tracker.log_model(object(), "risk_model", tenant_id="../tenant")

    initialize.assert_not_called()


def test_track_training_run_tags_tenant_and_uses_scoped_registry(monkeypatch):
    tracker = MagicMock()
    monkeypatch.setattr(tracker_module, "get_mlflow_tracker", lambda: tracker)
    model = object()

    tracker_module.track_training_run(
        model_version="risk_model",
        params={"max_depth": 4},
        metrics={"accuracy": 0.8},
        tenant_id="tenant_blue",
        model=model,
    )

    tracker.start_run.assert_called_once_with(
        run_name="train_tenant_blue_risk_model",
        tags={"tenant_id": "tenant_blue"},
    )
    tracker.log_params.assert_called_once_with({"max_depth": 4, "tenant_id": "tenant_blue"})
    tracker.log_metrics.assert_called_once_with({"accuracy": 0.8})
    tracker.log_model.assert_called_once_with(model, "risk_model", tenant_id="tenant_blue")
    tracker.end_run.assert_called_once()
