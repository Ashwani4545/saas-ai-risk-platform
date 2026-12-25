"""Tenant-scoped, validated customer feature retrieval.

The service keeps a small pandas-backed offline feature store behind a stable
interface. Reads are scoped by (tenant_id, customer_id); the shared snapshot is
validated on load and protected against concurrent refresh/read operations.
"""
import os
import threading

import numpy as np
import pandas as pd

from core.tenancy import tenant_scoped_seed, validate_tenant_id

FEATURES_PATH = "data/customer_features.parquet"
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
KEY_COLUMNS = ["customer_id", "tenant_id"]
REQUIRED_COLUMNS = KEY_COLUMNS + FEATURE_COLUMNS


def _validate_customer_id(customer_id: int) -> int:
    """Reject booleans, fractional values, and non-positive customer IDs."""
    if isinstance(customer_id, (bool, np.bool_)):
        raise ValueError("customer_id must be a positive integer")
    try:
        numeric_id = int(customer_id)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("customer_id must be a positive integer") from exc
    if numeric_id <= 0 or numeric_id != customer_id:
        raise ValueError("customer_id must be a positive integer")
    return numeric_id


class FeatureStoreService:
    def __init__(self):
        self._lock = threading.RLock()
        self._features_df = self._empty_frame()
        self.refresh()

    @staticmethod
    def _empty_frame() -> pd.DataFrame:
        return pd.DataFrame(columns=REQUIRED_COLUMNS + ["event_timestamp"])

    @staticmethod
    def _validate_frame(frame: pd.DataFrame) -> pd.DataFrame:
        if not isinstance(frame, pd.DataFrame):
            raise ValueError("feature dataset must be a pandas DataFrame")
        missing = [column for column in REQUIRED_COLUMNS if column not in frame.columns]
        if missing:
            raise ValueError(f"feature dataset is missing required columns: {', '.join(missing)}")

        validated = frame.copy(deep=True)
        if validated[KEY_COLUMNS].isnull().any().any():
            raise ValueError("feature dataset contains null tenant/customer identifiers")

        try:
            customer_ids = pd.to_numeric(validated["customer_id"], errors="raise")
        except (TypeError, ValueError) as exc:
            raise ValueError("feature dataset contains invalid customer IDs") from exc
        if (
            not np.isfinite(customer_ids.to_numpy(dtype=float)).all()
            or (customer_ids <= 0).any()
            or (customer_ids % 1 != 0).any()
        ):
            raise ValueError("feature dataset customer IDs must be positive integers")
        validated["customer_id"] = customer_ids.astype("int64")

        try:
            validated["tenant_id"] = validated["tenant_id"].map(validate_tenant_id)
        except (TypeError, ValueError) as exc:
            raise ValueError("feature dataset contains an invalid tenant ID") from exc

        if validated.duplicated(KEY_COLUMNS, keep=False).any():
            duplicates = validated.loc[validated.duplicated(KEY_COLUMNS, keep=False), KEY_COLUMNS]
            sample = duplicates.head(3).to_dict(orient="records")
            raise ValueError(f"feature dataset contains duplicate tenant/customer keys: {sample}")

        for column in FEATURE_COLUMNS:
            try:
                values = pd.to_numeric(validated[column], errors="raise")
            except (TypeError, ValueError) as exc:
                raise ValueError(f"feature dataset column {column} must be numeric") from exc
            if not np.isfinite(values.to_numpy(dtype=float)).all():
                raise ValueError(f"feature dataset column {column} contains non-finite values")
            validated[column] = values

        return validated

    def refresh(self) -> None:
        """Load and validate a fresh dataset, then atomically replace the snapshot."""
        if not os.path.exists(FEATURES_PATH):
            frame = self._empty_frame()
        else:
            try:
                frame = pd.read_parquet(FEATURES_PATH)
            except Exception as exc:
                raise RuntimeError(f"unable to read feature dataset at {FEATURES_PATH}") from exc
            frame = self._validate_frame(frame)
        with self._lock:
            self._features_df = frame

    def _snapshot(self) -> pd.DataFrame:
        with self._lock:
            return self._features_df.copy(deep=True)

    def get_features(self, customer_id: int, tenant_id: str) -> dict:
        """Get validated features for a customer, scoped to the requesting tenant."""
        customer_id = _validate_customer_id(customer_id)
        tenant_id = validate_tenant_id(tenant_id)
        frame = self._snapshot()
        if frame.empty:
            return self._get_default_features(customer_id, tenant_id)

        customer_data = frame[
            (frame["customer_id"] == customer_id) & (frame["tenant_id"] == tenant_id)
        ]
        if customer_data.empty:
            # Unknown and cross-tenant IDs have the same non-disclosing behavior.
            return self._get_default_features(customer_id, tenant_id)

        row = customer_data.iloc[0]
        return {
            "recency": float(row["recency"]),
            "frequency": float(row["frequency"]),
            "monetary": float(row["monetary"]),
            "account_age_days": int(row["account_age_days"]),
            "num_transactions": int(row["num_transactions"]),
            "avg_transaction_amount": float(row["avg_transaction_amount"]),
            "num_disputes": int(row["num_disputes"]),
            "credit_score": float(row["credit_score"]),
        }

    def _get_default_features(self, customer_id: int, tenant_id: str) -> dict:
        rng = np.random.default_rng(tenant_scoped_seed(tenant_id, customer_id))
        return {
            "recency": float(rng.exponential(10)),
            "frequency": float(rng.poisson(5) + 1),
            "monetary": float(rng.lognormal(5, 1)),
            "account_age_days": int(rng.integers(30, 365)),
            "num_transactions": int(rng.poisson(20)),
            "avg_transaction_amount": float(rng.lognormal(4, 0.5)),
            "num_disputes": int(rng.poisson(0.5)),
            "credit_score": float(np.clip(rng.normal(700, 50), 300, 850)),
        }

    def get_feature_vector(self, customer_id: int, tenant_id: str) -> np.ndarray:
        features = self.get_features(customer_id, tenant_id)
        return np.array([features[column] for column in FEATURE_COLUMNS], dtype=float)

    def get_training_frame(self, tenant_id: str = None) -> pd.DataFrame:
        """Return a defensive copy; no tenant means an explicit offline/global view."""
        frame = self._snapshot()
        if tenant_id is None:
            return frame
        tenant_id = validate_tenant_id(tenant_id)
        if "tenant_id" not in frame.columns:
            return frame.iloc[0:0].copy()
        return frame[frame["tenant_id"] == tenant_id].copy()


_feature_store = None
_feature_store_lock = threading.Lock()


def get_feature_store() -> FeatureStoreService:
    """Return the process-wide feature store, initializing it exactly once."""
    global _feature_store
    if _feature_store is None:
        with _feature_store_lock:
            if _feature_store is None:
                _feature_store = FeatureStoreService()
    return _feature_store
