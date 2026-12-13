"""Canonical hashing helpers for the tenant-scoped security audit chain."""
import hashlib
import json


def calculate_audit_event_hash(tenant_id, actor, action, target_fingerprint,
                               details_json, created_at, previous_hash):
    payload = {
        "tenant_id": tenant_id, "actor": actor, "action": action,
        "target_fingerprint": target_fingerprint, "details_json": details_json,
        "created_at": created_at, "previous_hash": previous_hash,
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
