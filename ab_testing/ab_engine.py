"""Deterministic, tenant-isolated A/B assignment and result persistence."""
import csv
import hashlib
from pathlib import Path
from typing import Optional

from core.tenancy import validate_tenant_id


def choose_model(user_id: int, tenant_id: str = "default") -> str:
    """Assign a customer consistently within a tenant without mutating global RNG state."""
    tenant_id = validate_tenant_id(tenant_id)
    assignment_key = f"{tenant_id}:{int(user_id)}".encode("utf-8")
    bucket = int.from_bytes(hashlib.sha256(assignment_key).digest()[:8], "big")
    return "model_A" if bucket < 2**63 else "model_B"


def get_ab_results_path(tenant_id: str) -> Path:
    """Return the isolated A/B result file for one validated tenant."""
    tenant_id = validate_tenant_id(tenant_id)
    return Path("data") / "ab_results" / f"{tenant_id}.csv"


def log_ab_result(
    user_id: int,
    model_version: str,
    outcome: str,
    tenant_id: Optional[str] = None,
) -> None:
    """Append one result to a tenant-specific file.

    Omitting tenant_id preserves the legacy helper behavior for existing callers
    and unit tests; API routes must always pass the authenticated tenant.
    """
    if model_version not in {"model_A", "model_B"}:
        raise ValueError("model_version must be model_A or model_B")
    if outcome not in {"prediction", "conversion", "bounce", "click", "purchase"}:
        raise ValueError("Unsupported A/B outcome")

    path = Path("data") / "ab_results.csv" if tenant_id is None else get_ab_results_path(tenant_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", newline="", encoding="utf-8") as result_file:
        csv.writer(result_file).writerow([int(user_id), model_version, outcome])
