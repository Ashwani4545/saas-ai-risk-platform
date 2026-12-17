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
