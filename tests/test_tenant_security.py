"""Regression tests for tenant identifier and fallback-data isolation."""
import pytest

from core.tenancy import tenant_scoped_seed, validate_tenant_id
from feature_store.feature_service import FeatureStoreService
from vector_store.faiss_store import VectorStore


@pytest.mark.parametrize("tenant_id", ["../outside", "/tmp/tenant", "tenant/child", "", "x" * 65, None])
def test_rejects_unsafe_tenant_identifiers(tenant_id):
    with pytest.raises(ValueError):
        validate_tenant_id(tenant_id)


def test_tenant_scoped_seed_is_stable_and_distinct():
    assert tenant_scoped_seed("tenant_a", 42) == tenant_scoped_seed("tenant_a", 42)
    assert tenant_scoped_seed("tenant_a", 42) != tenant_scoped_seed("tenant_b", 42)


def test_vector_store_rejects_path_traversal_tenant():
    with pytest.raises(ValueError):
        VectorStore(tenant_id="../outside")


def test_unknown_customer_fallback_is_tenant_scoped():
    service = FeatureStoreService()
    a = service._get_default_features(987654321, "tenant_a")
    b = service._get_default_features(987654321, "tenant_b")
    assert a == service._get_default_features(987654321, "tenant_a")
    assert a != b
