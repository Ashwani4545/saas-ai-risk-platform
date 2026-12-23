"""Population-stability monitoring for numeric model input features."""
from typing import Dict, Iterable

import numpy as np
import pandas as pd


def population_stability_index(reference: Iterable[float], current: Iterable[float], bins: int = 10) -> float:
    """Calculate PSI using reference quantiles as fixed bin boundaries.

    Values are expected to be finite numeric observations. The returned score
    is non-negative; common operational bands are <0.10 (small), 0.10-0.25
    (moderate), and >=0.25 (material drift).
    """
    if bins < 2:
        raise ValueError("bins must be at least 2")
    reference_values = np.asarray(list(reference), dtype=float)
    current_values = np.asarray(list(current), dtype=float)
    if reference_values.size == 0 or current_values.size == 0:
        raise ValueError("reference and current samples must not be empty")
    if not np.isfinite(reference_values).all() or not np.isfinite(current_values).all():
        raise ValueError("drift samples must contain only finite numeric values")

    edges = np.unique(np.quantile(reference_values, np.linspace(0, 1, bins + 1)))
    if edges.size == 1:
        # A constant baseline needs a narrow centre band so any material shift
        # lands outside the reference distribution instead of sharing its bin.
        tolerance = max(abs(float(edges[0])) * 1e-6, 1e-6)
        edges = np.array([-np.inf, edges[0] - tolerance, edges[0] + tolerance, np.inf])
    elif edges.size == 2:
        # Binary/low-cardinality features collapse most quantile boundaries.
        midpoint = float(edges[0] + (edges[1] - edges[0]) / 2)
        edges = np.array([-np.inf, midpoint, np.inf])
    else:
        edges[0] = -np.inf
        edges[-1] = np.inf

    expected_counts = np.histogram(reference_values, bins=edges)[0].astype(float)
    actual_counts = np.histogram(current_values, bins=edges)[0].astype(float)
    expected = (expected_counts + 1e-6) / (expected_counts.sum() + 1e-6 * len(expected_counts))
    actual = (actual_counts + 1e-6) / (actual_counts.sum() + 1e-6 * len(actual_counts))
    return float(np.sum((actual - expected) * np.log(actual / expected)))


def feature_drift_report(reference: pd.DataFrame, current: pd.DataFrame, features: Iterable[str]) -> Dict[str, Dict[str, float | str]]:
    """Return PSI and a simple severity band for each requested feature."""
    feature_names = list(features)
    if not feature_names:
        raise ValueError("at least one feature is required")
    missing = (set(feature_names) - set(reference.columns)) | (set(feature_names) - set(current.columns))
    if missing:
        raise ValueError(f"missing drift feature columns: {', '.join(sorted(missing))}")

    report = {}
    for feature in feature_names:
        psi = population_stability_index(reference[feature], current[feature])
        severity = "low" if psi < 0.10 else "moderate" if psi < 0.25 else "high"
        report[feature] = {"psi": round(psi, 6), "severity": severity}
    return report
