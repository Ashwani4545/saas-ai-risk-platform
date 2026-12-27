"""Tests for the Risk Model"""
import numpy as np

from models.risk_model import RiskModel, get_model, FEATURE_COLUMNS


class TestRiskModel:
    def test_model_loads_from_disk(self):
        """conftest trains and saves both models before the test session runs"""
        model = RiskModel("model_A").load()
        assert model.model is not None

    def test_missing_model_raises_clear_error(self):
        import pytest

        with pytest.raises(FileNotFoundError):
            RiskModel("model_nonexistent").load()

    def test_predict_returns_valid_shape(self):
        model = RiskModel("model_A").load()
        features = np.random.default_rng(1).normal(size=len(FEATURE_COLUMNS))

        result = model.predict(features)

        assert 0 <= result["risk_score"] <= 1
        assert result["risk_class"] in (0, 1)
        assert result["model_version"] == "model_A"

    def test_get_model_caching(self):
        model1 = get_model("model_A")
        model2 = get_model("model_A")
        assert model1 is model2


class TestModelInputValidation:
    def test_unknown_model_version_is_rejected_before_path_resolution(self):
        import pytest

        with pytest.raises(ValueError, match="model_version"):
            RiskModel("../../outside")

    def test_prediction_rejects_wrong_feature_count(self):
        import numpy as np
        import pytest

        model = RiskModel("model_A")
        with pytest.raises(ValueError, match="exactly 8 values"):
            model.predict(np.ones(7))

    def test_prediction_rejects_non_finite_features(self):
        import numpy as np
        import pytest

        model = RiskModel("model_A")
        features = np.ones(8)
        features[3] = np.nan
        with pytest.raises(ValueError, match="finite"):
            model.predict(features)


class TestABTestModels:
    def test_different_models_for_ab(self):
        model_a = RiskModel("model_A").load()
        model_b = RiskModel("model_B").load()

        assert type(model_a.model).__name__ == "RandomForestClassifier"
        assert type(model_b.model).__name__ == "GradientBoostingClassifier"


class TestTrainingMetrics:
    def test_metrics_file_written(self):
        import json
        import os

        assert os.path.exists("models/trained/metrics.json")
        with open("models/trained/metrics.json") as f:
            metrics = json.load(f)

        for version in ("model_A", "model_B"):
            result = metrics[version]
            assert 0.5 <= result["auc"] <= 1.0, "model should beat random guessing"
            assert 0.0 <= result["average_precision"] <= 1.0
            assert 0.0 <= result["balanced_accuracy"] <= 1.0
            assert 0.0 <= result["brier_score"] <= 1.0
            assert result["test_samples"] > 0
            assert 0.0 <= result["positive_rate"] <= 1.0
            assert len(result["confusion_matrix"]) == 2
            assert all(len(row) == 2 for row in result["confusion_matrix"])


class TestTenantModelIsolation:
    def test_tenant_model_artifacts_are_separate(self, tmp_path, monkeypatch):
        import pandas as pd
        import models.risk_model as risk_model

        monkeypatch.setattr(risk_model, "MODEL_DIR", str(tmp_path))
        rows = []
        for tenant_id in ("tenant_1", "tenant_2"):
            for index in range(100):
                rows.append({"tenant_id": tenant_id, "recency": float(index % 20), "frequency": float(index % 8 + 1), "monetary": float(index * 10 + 100), "account_age_days": int(index + 30), "num_transactions": int(index % 30 + 1), "avg_transaction_amount": float(index + 5), "num_disputes": int(index % 3), "credit_score": float(600 + index % 200), "risk_label": int(index % 2)})
        risk_model.train_and_save_models(training_frame=pd.DataFrame(rows), tenant_id="tenant_1")
        tenant_one = tmp_path / "tenants" / "tenant_1"
        assert (tenant_one / "model_A.joblib").exists()
        assert (tenant_one / "model_B.joblib").exists()
        assert (tenant_one / "metrics.json").exists()
        assert not (tmp_path / "tenants" / "tenant_2").exists()
        assert not (tmp_path / "model_A.joblib").exists()

    def test_tenant_model_cache_key_includes_tenant(self):
        from models.risk_model import RiskModel
        assert RiskModel("model_A")._model_dir() != RiskModel("model_A", "tenant_1")._model_dir()


    def test_training_invalidates_cached_tenant_models(self, tmp_path, monkeypatch):
        import pandas as pd
        import models.risk_model as risk_model

        monkeypatch.setattr(risk_model, "MODEL_DIR", str(tmp_path))
        risk_model._models[("tenant_1", "model_A")] = object()
        rows = []
        for index in range(100):
            rows.append({
                "tenant_id": "tenant_1",
                "recency": float(index % 20),
                "frequency": float(index % 8 + 1),
                "monetary": float(index * 10 + 100),
                "account_age_days": int(index + 30),
                "num_transactions": int(index % 30 + 1),
                "avg_transaction_amount": float(index + 5),
                "num_disputes": int(index % 3),
                "credit_score": float(600 + index % 200),
                "risk_label": int(index % 2),
            })
        risk_model.train_and_save_models(training_frame=pd.DataFrame(rows), tenant_id="tenant_1")
        assert ("tenant_1", "model_A") not in risk_model._models

    def test_training_rejects_missing_feature_columns(self):
        import pandas as pd
        import pytest
        from models.risk_model import train_and_save_models

        with pytest.raises(ValueError, match="missing required columns"):
            train_and_save_models(
                pd.DataFrame({"tenant_id": ["tenant_1"] * 20, "risk_label": [0, 1] * 10}),
                tenant_id="tenant_1",
            )

    def test_training_rejects_non_finite_features(self):
        import numpy as np
        import pandas as pd
        import pytest
        from models.risk_model import FEATURE_COLUMNS, train_and_save_models

        rows = []
        for index in range(20):
            row = {column: float(index + 1) for column in FEATURE_COLUMNS}
            row["tenant_id"] = "tenant_1"
            row["risk_label"] = index % 2
            rows.append(row)
        rows[0]["credit_score"] = np.nan

        with pytest.raises(ValueError, match="finite values"):
            train_and_save_models(pd.DataFrame(rows), tenant_id="tenant_1")

    def test_training_rejects_non_binary_labels(self):
        import pandas as pd
        import pytest
        from models.risk_model import FEATURE_COLUMNS, train_and_save_models

        rows = []
        for index in range(20):
            row = {column: float(index + 1) for column in FEATURE_COLUMNS}
            row["tenant_id"] = "tenant_1"
            row["risk_label"] = 2 if index == 0 else index % 2
            rows.append(row)

        with pytest.raises(ValueError, match="binary values"):
            train_and_save_models(pd.DataFrame(rows), tenant_id="tenant_1")

    def test_tenant_training_rejects_single_class_data(self):
        import pandas as pd
        import pytest
        from models.risk_model import train_and_save_models

        rows = [{
            "tenant_id": "tenant_1",
            "recency": 1.0,
            "frequency": 2.0,
            "monetary": 100.0,
            "account_age_days": 30,
            "num_transactions": 2,
            "avg_transaction_amount": 50.0,
            "num_disputes": 0,
            "credit_score": 700.0,
            "risk_label": 0,
        } for _ in range(20)]
        with pytest.raises(ValueError, match="two examples of each risk class"):
            train_and_save_models(pd.DataFrame(rows), tenant_id="tenant_1")


class TestBoundedTenantModelCache:
    def test_model_cache_evicts_least_recently_used_tenant(self, monkeypatch):
        import models.risk_model as risk_model

        class DummyModel:
            def __init__(self, model_version, tenant_id):
                self.model_version = model_version
                self.tenant_id = tenant_id

            def load(self):
                return self

        monkeypatch.setattr(risk_model, "RiskModel", DummyModel)
        monkeypatch.setattr(risk_model, "MODEL_CACHE_MAX_SIZE", 2)
        with risk_model._models_lock:
            risk_model._models.clear()

        first = risk_model.get_model("model_A", "tenant_1")
        risk_model.get_model("model_A", "tenant_2")
        assert risk_model.get_model("model_A", "tenant_1") is first
        risk_model.get_model("model_A", "tenant_3")

        assert len(risk_model._models) == 2
        assert ("tenant_1", "model_A") in risk_model._models
        assert ("tenant_2", "model_A") not in risk_model._models
        assert ("tenant_3", "model_A") in risk_model._models
        with risk_model._models_lock:
            risk_model._models.clear()
