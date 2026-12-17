"""HMAC-signed audit-chain checkpoints for off-database integrity anchoring."""
import hashlib
import hmac
import json

CHECKPOINT_VERSION = 1


def _canonical_json(value):
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")


def _validate_tenant_heads(tenant_heads):
    if not isinstance(tenant_heads, dict):
        raise ValueError("checkpoint tenants must be an object")
    for tenant_id, head in tenant_heads.items():
        if not isinstance(tenant_id, str) or not tenant_id or len(tenant_id) > 128:
            raise ValueError("checkpoint contains an invalid tenant identifier")
        if not isinstance(head, dict):
            raise ValueError("each tenant checkpoint must be an object")
        count = head.get("event_count")
        head_hash = head.get("head_hash")
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            raise ValueError("event_count must be a non-negative integer")
        if count == 0:
            if head_hash is not None:
                raise ValueError("an empty audit chain must have a null head_hash")
        elif (
            not isinstance(head_hash, str)
            or len(head_hash) != 64
            or any(char not in "0123456789abcdef" for char in head_hash)
        ):
            raise ValueError("a non-empty audit chain must have a SHA-256 head_hash")


def _signing_key_bytes(signing_key):
    if isinstance(signing_key, str):
        signing_key = signing_key.encode("utf-8")
    if not isinstance(signing_key, bytes) or len(signing_key) < 32:
        raise ValueError("AUDIT_CHECKPOINT_HMAC_KEY must contain at least 32 bytes")
    return signing_key


def create_signed_checkpoint(tenant_heads, created_at, signing_key):
    """Create a portable checkpoint; the signing key is never included."""
    _validate_tenant_heads(tenant_heads)
    if not isinstance(created_at, str) or not created_at:
        raise ValueError("created_at is required")
    payload = {
        "version": CHECKPOINT_VERSION,
        "created_at": created_at,
        "tenants": tenant_heads,
    }
    signature = hmac.new(
        _signing_key_bytes(signing_key),
        _canonical_json(payload),
        hashlib.sha256,
    ).hexdigest()
    return {"payload": payload, "signature": signature}


def verify_signed_checkpoint(document, signing_key):
    """Validate the checkpoint structure and its HMAC signature."""
    if not isinstance(document, dict) or set(document) != {"payload", "signature"}:
        raise ValueError("invalid checkpoint document structure")
    payload = document["payload"]
    signature = document["signature"]
    if (
        not isinstance(payload, dict)
        or set(payload) != {"version", "created_at", "tenants"}
        or type(payload.get("version")) is not int
        or payload["version"] != CHECKPOINT_VERSION
    ):
        raise ValueError("unsupported audit checkpoint version or structure")
    if not isinstance(payload["created_at"], str) or not payload["created_at"]:
        raise ValueError("checkpoint created_at is required")
    if not isinstance(signature, str) or len(signature) != 64:
        raise ValueError("invalid checkpoint signature")
    _validate_tenant_heads(payload.get("tenants"))
    expected = hmac.new(
        _signing_key_bytes(signing_key),
        _canonical_json(payload),
        hashlib.sha256,
    ).hexdigest()
    if not hmac.compare_digest(signature, expected):
        raise ValueError("audit checkpoint signature verification failed")
    return payload



def compare_checkpoint_prefixes(tenant_checkpoints, ordered_events):
    """Compare checkpoint heads with ordered current events, allowing later appends."""
    _validate_tenant_heads(tenant_checkpoints)
    observed = {
        tenant_id: {"count": 0, "checkpoint_hash": None}
        for tenant_id in tenant_checkpoints
    }
    for row in ordered_events:
        tenant_id = row["tenant_id"]
        state = observed.get(tenant_id)
        if state is None:
            continue
        state["count"] += 1
        checkpoint = tenant_checkpoints[tenant_id]
        if state["count"] == checkpoint["event_count"]:
            state["checkpoint_hash"] = row["event_hash"]

    failures = []
    for tenant_id, checkpoint in tenant_checkpoints.items():
        state = observed[tenant_id]
        if state["count"] < checkpoint["event_count"]:
            failures.append({
                "tenant_id": tenant_id,
                "reason": "audit history is shorter than checkpoint",
            })
        elif (
            checkpoint["event_count"]
            and state["checkpoint_hash"] != checkpoint["head_hash"]
        ):
            failures.append({
                "tenant_id": tenant_id,
                "reason": "checkpointed chain prefix does not match",
            })
    return not failures, failures
