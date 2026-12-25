"""Tests for the tenant-scoped feature store."""
import threading

import numpy as np
import pandas as pd
import pytest

from feature_store.feature_service import (
    FEATURE_COLUMNS,
    FeatureStoreService,
    get_feature_store,
)


class TestFeatureStoreService:
    def test_get_features_returns_dict(self):
        service = FeatureStoreService()
        features = service.get_features(1, "tenant_1")
        assert isinstance(features, dict)
        assert {"recency", "frequency", "monetary"} <= set(features)

    def test_get_features_returns_numeric_values(self):
        service = FeatureStoreService()
        features = service.get_features(1, "tenant_1")
        assert all(isinstance(value, (int, float)) for value in features.values())

    def test_get_feature_vector(self):
        service = FeatureStoreService()
        vector = service.get_feature_vector(1, "tenant_1")
        assert isinstance(vector, np.ndarray)
        assert len(vector) == len(FEATURE_COLUMNS)
        assert np.isfinite(vector).all()

    def test_default_features_for_unknown_customer(self):
        service = FeatureStoreService()
        features = service.get_features(999999, "tenant_1")
        assert isinstance(features, dict)
        assert len(features) == len(FEATURE_COLUMNS)

    def test_singleton_pattern(self):
        store1 = get_feature_store()
        store2 = get_feature_store()
        assert store1 is store2

    @pytest.mark.parametrize("customer_id", [0, -1, 1.5, True, None, "invalid"])
    def test_rejects_invalid_customer_ids(self, customer_id):
        service = FeatureStoreService()
        with pytest.raises(ValueError, match="customer_id"):
            service.get_features(customer_id, "tenant_1")

    def test_rejects_invalid_tenant_id(self):
        service = FeatureStoreService()
        with pytest.raises(ValueError, match="tenant_id"):
            service.get_features(1, "../tenant")


def _valid_frame():
    return pd.DataFrame(
        [
            {
                "customer_id": 1,
                "tenant_id": "tenant_1",
                **{column: 1.0 for column in FEATURE_COLUMNS},
            }
        ]
    )


class TestFeatureStoreDatasetValidation:
    def test_rejects_missing_required_columns(self):
        frame = _valid_frame().drop(columns=["credit_score"])
        with pytest.raises(ValueError, match="missing required columns"):
            FeatureStoreService._validate_frame(frame)

    def test_rejects_duplicate_tenant_customer_rows(self):
        frame = pd.concat([_valid_frame(), _valid_frame()], ignore_index=True)
        with pytest.raises(ValueError, match="duplicate"):
            FeatureStoreService._validate_frame(frame)

    @pytest.mark.parametrize("bad_value", [np.nan, np.inf, -np.inf, "not-a-number"])
    def test_rejects_non_finite_or_non_numeric_features(self, bad_value):
        frame = _valid_frame()
        frame.loc[0, "credit_score"] = bad_value
        with pytest.raises(ValueError, match="credit_score"):
            FeatureStoreService._validate_frame(frame)

    @pytest.mark.parametrize("bad_id", [0, -1, 1.2, np.inf, np.nan])
    def test_rejects_invalid_dataset_customer_ids(self, bad_id):
        frame = _valid_frame()
        frame.loc[0, "customer_id"] = bad_id
        with pytest.raises(ValueError, match="customer IDs"):
            FeatureStoreService._validate_frame(frame)

    def test_rejects_invalid_dataset_tenant(self):
        frame = _valid_frame()
        frame.loc[0, "tenant_id"] = "../other"
        with pytest.raises(ValueError, match="tenant ID"):
            FeatureStoreService._validate_frame(frame)


class TestFeatureStoreTenantIsolation:
    def test_real_customer_not_leaked_to_other_tenant(self):
        service = FeatureStoreService()
        as_owner = service.get_features(1, "tenant_1")
        as_other = service.get_features(1, "tenant_nonexistent")
        assert as_owner != as_other

    def test_training_frame_is_filtered_and_defensively_copied(self):
        service = FeatureStoreService()
        tenant_one = service.get_training_frame(tenant_id="tenant_1")
        tenant_two = service.get_training_frame(tenant_id="tenant_2")
        assert len(tenant_one) > 0
        assert len(tenant_two) > 0
        assert set(tenant_one["tenant_id"]) == {"tenant_1"}
        assert set(tenant_two["tenant_id"]) == {"tenant_2"}
        tenant_one.drop(tenant_one.index, inplace=True)
        assert len(service.get_training_frame(tenant_id="tenant_1")) > 0

    def test_concurrent_reads_and_training_snapshots_are_safe(self):
        service = FeatureStoreService()
        errors = []

        def read_features():
            try:
                for _ in range(50):
                    service.get_features(1, "tenant_1")
                    service.get_training_frame("tenant_1")
            except Exception as exc:  # pragma: no cover - asserted below
                errors.append(exc)

        threads = [threading.Thread(target=read_features) for _ in range(6)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        assert errors == []
