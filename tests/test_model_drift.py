"""Tests for population-stability drift analysis."""
import numpy as np
import pandas as pd
import pytest

from monitoring.drift import feature_drift_report, population_stability_index


def test_psi_is_near_zero_for_identical_distributions():
    reference = np.linspace(0, 1, 1000)
    assert population_stability_index(reference, reference) == pytest.approx(0.0, abs=1e-8)


def test_psi_detects_material_feature_distribution_shift():
    reference = np.linspace(0, 1, 1000)
    current = np.linspace(2, 3, 1000)
    assert population_stability_index(reference, current) >= 0.25


def test_psi_detects_shift_from_constant_reference_feature():
    reference = np.full(100, 700.0)
    current = np.full(100, 720.0)
    assert population_stability_index(reference, current) >= 0.25


def test_psi_handles_binary_reference_features():
    reference = np.array([0] * 500 + [1] * 500)
    current = np.array([1] * 1000)
    assert population_stability_index(reference, current) >= 0.25


def test_psi_rejects_empty_and_non_finite_samples():
    with pytest.raises(ValueError, match="must not be empty"):
        population_stability_index([], [1, 2, 3])
    with pytest.raises(ValueError, match="finite"):
        population_stability_index([1, 2, 3], [1, np.nan, 3])


def test_feature_drift_report_returns_bounded_severity_labels():
    reference = pd.DataFrame({"credit_score": np.linspace(600, 800, 100)})
    current = pd.DataFrame({"credit_score": np.linspace(300, 500, 100)})
    report = feature_drift_report(reference, current, ["credit_score"])
    assert report["credit_score"]["severity"] == "high"
    assert report["credit_score"]["psi"] >= 0.25
