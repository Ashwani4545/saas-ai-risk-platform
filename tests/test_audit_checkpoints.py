"""Tests for portable HMAC-signed audit-chain checkpoints."""
import copy

import pytest

from core.audit_checkpoint import create_signed_checkpoint, verify_signed_checkpoint


KEY = "test-only-signing-key-with-at-least-32-bytes"


def _heads():
    return {
        "tenant_a": {"event_count": 2, "head_hash": "a" * 64},
        "tenant_b": {"event_count": 0, "head_hash": None},
    }


def test_signed_checkpoint_round_trips_without_exposing_key():
    document = create_signed_checkpoint(_heads(), "2026-12-17T00:00:00+00:00", KEY)

    payload = verify_signed_checkpoint(document, KEY)

    assert payload["tenants"] == _heads()
    assert KEY not in str(document)
    assert len(document["signature"]) == 64


def test_signed_checkpoint_rejects_payload_tampering():
    document = create_signed_checkpoint(_heads(), "2026-12-17T00:00:00+00:00", KEY)
    changed = copy.deepcopy(document)
    changed["payload"]["tenants"]["tenant_a"]["event_count"] = 3

    with pytest.raises(ValueError, match="signature verification failed"):
        verify_signed_checkpoint(changed, KEY)


def test_signed_checkpoint_rejects_wrong_key():
    document = create_signed_checkpoint(_heads(), "2026-12-17T00:00:00+00:00", KEY)

    with pytest.raises(ValueError, match="signature verification failed"):
        verify_signed_checkpoint(document, "another-key-that-is-also-long-enough")


@pytest.mark.parametrize(
    "heads",
    [
        {"tenant_a": {"event_count": -1, "head_hash": "a" * 64}},
        {"tenant_a": {"event_count": 1, "head_hash": "not-a-hash"}},
        {"tenant_a": {"event_count": 0, "head_hash": "a" * 64}},
    ],
)
def test_checkpoint_rejects_invalid_tenant_heads(heads):
    with pytest.raises(ValueError):
        create_signed_checkpoint(heads, "2026-12-17T00:00:00+00:00", KEY)


def test_checkpoint_requires_separate_strong_signing_key():
    with pytest.raises(ValueError, match="at least 32 bytes"):
        create_signed_checkpoint(_heads(), "2026-12-17T00:00:00+00:00", "short")


def test_checkpoint_prefix_comparison_allows_new_appended_events():
    from core.audit_checkpoint import compare_checkpoint_prefixes

    checkpoints = {
        "tenant_a": {"event_count": 2, "head_hash": "b" * 64},
        "tenant_b": {"event_count": 0, "head_hash": None},
    }
    events = [
        {"tenant_id": "tenant_a", "event_hash": "a" * 64},
        {"tenant_id": "tenant_a", "event_hash": "b" * 64},
        {"tenant_id": "tenant_a", "event_hash": "c" * 64},
        {"tenant_id": "tenant_b", "event_hash": "d" * 64},
        {"tenant_id": "new_tenant", "event_hash": "e" * 64},
    ]

    valid, failures = compare_checkpoint_prefixes(checkpoints, events)

    assert valid
    assert failures == []


def test_checkpoint_prefix_comparison_detects_rollback_and_rewrite():
    from core.audit_checkpoint import compare_checkpoint_prefixes

    checkpoint = {"tenant_a": {"event_count": 2, "head_hash": "b" * 64}}
    truncated = [{"tenant_id": "tenant_a", "event_hash": "a" * 64}]
    rewritten = [
        {"tenant_id": "tenant_a", "event_hash": "a" * 64},
        {"tenant_id": "tenant_a", "event_hash": "f" * 64},
        {"tenant_id": "tenant_a", "event_hash": "c" * 64},
    ]

    valid_truncated, failures_truncated = compare_checkpoint_prefixes(checkpoint, truncated)
    valid_rewritten, failures_rewritten = compare_checkpoint_prefixes(checkpoint, rewritten)

    assert not valid_truncated
    assert failures_truncated[0]["reason"] == "audit history is shorter than checkpoint"
    assert not valid_rewritten
    assert failures_rewritten[0]["reason"] == "checkpointed chain prefix does not match"


def test_database_chain_verification_rejects_recomputed_hash_mismatch(monkeypatch):
    from scripts import audit_checkpoint

    monkeypatch.setattr(
        audit_checkpoint.db,
        "verify_security_audit_chain",
        lambda tenant_id: {
            "valid": False,
            "first_invalid_event_id": 42,
        },
    )

    with pytest.raises(SystemExit, match="tenant_a.*42"):
        audit_checkpoint._verify_database_chains(["tenant_a"])


def test_database_chain_verification_checks_each_tenant(monkeypatch):
    from scripts import audit_checkpoint

    checked = []
    monkeypatch.setattr(
        audit_checkpoint.db,
        "verify_security_audit_chain",
        lambda tenant_id: checked.append(tenant_id) or {"valid": True},
    )

    audit_checkpoint._verify_database_chains(["tenant_b", "tenant_a", "tenant_b"])

    assert checked == ["tenant_a", "tenant_b"]
