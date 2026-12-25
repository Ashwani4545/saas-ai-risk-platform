"""Risk prediction models.

Previous version trained on labels generated from a formula over pure
random noise, with no train/test split and no metrics printed anywhere -
so there was no way to tell if the model was any good, or even meaningfully
different from a coin flip. This version:
  - trains on the tenant-scoped, feature-driven labels from
    data/generate_features.py
  - holds out a test split and reports AUC/precision/recall/accuracy
  - writes those metrics to models/trained/metrics.json so they're checked
    in and visible, not just printed once during a training run
"""
import json
import os
import re
import threading
from collections import OrderedDict
from typing import Any, Dict, Optional

import joblib
import numpy as np
import pandas as pd
from sklearn.ensemble import GradientBoostingClassifier, RandomForestClassifier
from sklearn.model_selection import train_test_split
from sklearn.metrics import (
    accuracy_score,
    average_precision_score,
    balanced_accuracy_score,
    brier_score_loss,
    confusion_matrix,
    f1_score,
    precision_score,
    recall_score,
    roc_auc_score,
)
from core.tenancy import validate_tenant_id

MODEL_DIR = "models/trained"
FEATURE_COLUMNS = [
    "recency",
    "frequency",
    "monetary",
    "account_age_days",
    "num_transactions",
    "avg_transaction_amount",
    "num_disputes",
    "credit_score",
]


class RiskModel:
    def __init__(self, model_version: str = "model_A", tenant_id: Optional[str] = None):
        if not isinstance(model_version, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", model_version):
            raise ValueError("model_version must be 1-64 safe alphanumeric, underscore or hyphen characters")
        self.model_version = model_version
        self.tenant_id = validate_tenant_id(tenant_id) if tenant_id is not None else None
        self.model = None

    def _model_dir(self) -> str:
        if self.tenant_id is None:
            return MODEL_DIR
        return os.path.join(MODEL_DIR, "tenants", self.tenant_id)

    def load(self):
        path = os.path.join(self._model_dir(), f"{self.model_version}.joblib")
        if not os.path.exists(path):
            raise FileNotFoundError(
                f"No trained model at {path}. Run `python -m models.risk_model` to train one first."
            )
        self.model = joblib.load(path)
        return self

    def predict(self, feature_vector: np.ndarray) -> Dict:
        """Predict only from a finite vector matching the trained feature schema."""
        vector = np.asarray(feature_vector, dtype=float)
        if vector.ndim != 1 or vector.shape[0] != len(FEATURE_COLUMNS):
            raise ValueError(f"feature_vector must contain exactly {len(FEATURE_COLUMNS)} values")
        if not np.isfinite(vector).all():
            raise ValueError("feature_vector must contain only finite numeric values")
        if self.model is None:
            self.load()
        proba = self.model.predict_proba(vector.reshape(1, -1))[0]
        risk_score = float(proba[1])
        return {
            "risk_score": risk_score,
            "risk_class": int(risk_score >= 0.5),
            "model_version": self.model_version,
        }


# Bound per-process model retention; tenant count must not create unbounded memory use.
MODEL_CACHE_MAX_SIZE = 32
_models: "OrderedDict[tuple, RiskModel]" = OrderedDict()
_models_lock = threading.RLock()


def get_model(model_version: str = "model_A", tenant_id: Optional[str] = None) -> RiskModel:
    """Load tenant-specific artifacts through a bounded, thread-safe LRU cache."""
    normalized_tenant = validate_tenant_id(tenant_id) if tenant_id is not None else None
    cache_key = (normalized_tenant, model_version)
    with _models_lock:
        cached = _models.get(cache_key)
        if cached is not None:
            _models.move_to_end(cache_key)
            return cached
        loaded = RiskModel(model_version, normalized_tenant).load()
        _models[cache_key] = loaded
        while len(_models) > MODEL_CACHE_MAX_SIZE:
            _models.popitem(last=False)
        return loaded


def _evaluate(model, X_test, y_test) -> Dict[str, Any]:
    """Return discrimination, threshold, calibration, and support diagnostics."""
    y_pred = model.predict(X_test)
    y_proba = model.predict_proba(X_test)[:, 1]
    if len(np.unique(y_test)) != 2:
        raise ValueError("Evaluation data must contain both risk classes")

    return {
        "auc": round(float(roc_auc_score(y_test, y_proba)), 4),
        "average_precision": round(float(average_precision_score(y_test, y_proba)), 4),
        "accuracy": round(float(accuracy_score(y_test, y_pred)), 4),
        "balanced_accuracy": round(float(balanced_accuracy_score(y_test, y_pred)), 4),
        "precision": round(float(precision_score(y_test, y_pred, zero_division=0)), 4),
        "recall": round(float(recall_score(y_test, y_pred, zero_division=0)), 4),
        "f1": round(float(f1_score(y_test, y_pred, zero_division=0)), 4),
        "brier_score": round(float(brier_score_loss(y_test, y_proba)), 4),
        "test_samples": int(len(y_test)),
        "positive_rate": round(float(np.mean(y_test)), 4),
        "confusion_matrix": confusion_matrix(y_test, y_pred, labels=[0, 1]).tolist(),
    }


def train_and_save_models(training_frame: Optional["pd.DataFrame"] = None, tenant_id: Optional[str] = None) -> Dict[str, Dict]:
    """Train on one tenant slice, or globally only for trusted offline jobs."""
    from feature_store.feature_service import get_feature_store

    if tenant_id is not None:
        tenant_id = validate_tenant_id(tenant_id)
    if training_frame is None:
        training_frame = get_feature_store().get_training_frame(tenant_id=tenant_id)
    elif tenant_id is not None:
        if "tenant_id" not in training_frame.columns:
            raise ValueError("Tenant-scoped training requires a tenant_id column")
        training_frame = training_frame[training_frame["tenant_id"] == tenant_id].copy()

    if training_frame is None or len(training_frame) < 10:
        raise ValueError("At least 10 tenant training rows are required")

    required_columns = set(FEATURE_COLUMNS + ["risk_label"])
    missing_columns = sorted(required_columns.difference(training_frame.columns))
    if missing_columns:
        raise ValueError(f"Training data is missing required columns: {', '.join(missing_columns)}")

    try:
        X = training_frame[FEATURE_COLUMNS].apply(pd.to_numeric, errors="raise").to_numpy(dtype=float)
        y_values = pd.to_numeric(training_frame["risk_label"], errors="raise").to_numpy(dtype=float)
    except (TypeError, ValueError) as exc:
        raise ValueError("Training features and risk_label must be numeric") from exc

    if not np.isfinite(X).all() or not np.isfinite(y_values).all():
        raise ValueError("Training features and risk_label must contain only finite values")
    if not np.isin(y_values, [0, 1]).all():
        raise ValueError("risk_label must contain only binary values 0 or 1")

    y = y_values.astype(int)
    class_counts = pd.Series(y).value_counts()
    if len(class_counts) < 2 or int(class_counts.min()) < 2:
        raise ValueError("Tenant training data must contain at least two examples of each risk class")

    X_train, X_test, y_train, y_test = train_test_split(X, y, test_size=0.2, random_state=42, stratify=y)

    output_dir = os.path.join(MODEL_DIR, "tenants", tenant_id) if tenant_id is not None else MODEL_DIR
    os.makedirs(output_dir, exist_ok=True)
    all_metrics = {}

    model_a = RandomForestClassifier(n_estimators=200, max_depth=8, random_state=42, class_weight="balanced")
    model_a.fit(X_train, y_train)
    joblib.dump(model_a, os.path.join(output_dir, "model_A.joblib"))
    all_metrics["model_A"] = _evaluate(model_a, X_test, y_test)
    print(f"Trained and saved model_A - {all_metrics['model_A']}")

    model_b = GradientBoostingClassifier(n_estimators=150, max_depth=3, random_state=42)
    model_b.fit(X_train, y_train)
    joblib.dump(model_b, os.path.join(output_dir, "model_B.joblib"))
    all_metrics["model_B"] = _evaluate(model_b, X_test, y_test)
    print(f"Trained and saved model_B - {all_metrics['model_B']}")

    with open(os.path.join(output_dir, "metrics.json"), "w") as f:
        json.dump(all_metrics, f, indent=2)

    # Drop cached estimators so a retrained tenant model is served immediately.
    if tenant_id is not None:
        with _models_lock:
            _models.pop((tenant_id, "model_A"), None)
            _models.pop((tenant_id, "model_B"), None)

    return all_metrics


if __name__ == "__main__":
    train_and_save_models()
