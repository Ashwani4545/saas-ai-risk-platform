"""Prometheus metrics must not expose tenant identifiers as labels."""
from monitoring.metrics import (
    PREDICTIONS_COUNT,
    REQUEST_COUNT,
    RISK_SCORE,
    get_metrics,
    record_prediction,
)


def test_prometheus_metric_labels_have_bounded_cardinality():
    assert REQUEST_COUNT._labelnames == ("method", "endpoint", "status")
    assert PREDICTIONS_COUNT._labelnames == ("model_version", "risk_class")
    assert RISK_SCORE._labelnames == ("model_version",)


def test_prediction_metrics_do_not_publish_tenant_identifier():
    tenant_marker = "private-tenant-marker-should-not-be-exported"
    record_prediction(
        model_version="cardinality-test-model",
        tenant_id=tenant_marker,
        risk_score=0.73,
        risk_class=1,
        latency=0.012,
    )

    exposition = get_metrics().decode("utf-8")
    assert tenant_marker not in exposition
    assert 'risk_platform_predictions_total{model_version="cardinality-test-model",risk_class="1"}' in exposition
