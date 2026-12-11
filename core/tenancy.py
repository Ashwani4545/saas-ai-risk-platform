"""Shared tenant identifier validation and tenant-specific deterministic seeds."""
import hashlib
import re

_TENANT_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")


def validate_tenant_id(tenant_id: str) -> str:
    """Accept only bounded, path-safe tenant identifiers."""
    if not isinstance(tenant_id, str) or not _TENANT_ID_PATTERN.fullmatch(tenant_id):
        raise ValueError("tenant_id must be 1-64 characters and contain only letters, digits, underscore or hyphen")
    return tenant_id


def tenant_scoped_seed(tenant_id: str, customer_id: int) -> int:
    """Generate a stable seed that cannot correlate fallback data across tenants."""
    validate_tenant_id(tenant_id)
    digest = hashlib.sha256(f"{tenant_id}:{int(customer_id)}".encode("utf-8")).digest()
    return int.from_bytes(digest[:8], byteorder="big", signed=False)
