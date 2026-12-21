"""Tests for the read-only S3 backup retention configuration audit."""
import json
import os
import subprocess
from pathlib import Path

import pytest

from scripts.audit_s3_backup_retention import (
    audit_bucket,
    lifecycle_expiration_rules,
)


def test_lifecycle_expiration_actions_are_reported_for_review():
    rules = lifecycle_expiration_rules({
        "Rules": [
            {"ID": "keep", "Status": "Enabled", "Transition": {"Days": 30, "StorageClass": "GLACIER"}},
            {"ID": "expire-current", "Status": "Enabled", "Expiration": {"Days": 365}},
            {"ID": "expire-old", "Status": "Enabled", "NoncurrentVersionExpiration": {"NoncurrentDays": 90}},
        ]
    })
    assert [rule["id"] for rule in rules] == ["expire-current", "expire-old"]


def test_requires_bucket_versioning(monkeypatch):
    def fake_aws(*args):
        if "get-bucket-versioning" in args:
            return {"Status": "Suspended"}
        raise AssertionError("later checks must not run when versioning is disabled")

    monkeypatch.setattr("scripts.audit_s3_backup_retention.aws_json", fake_aws)
    with pytest.raises(RuntimeError, match="versioning must be Enabled"):
        audit_bucket("backup-bucket", False)


def test_reports_enabled_versioning_and_optional_missing_object_lock(monkeypatch):
    responses = {
        "get-bucket-versioning": {"Status": "Enabled"},
        "get-object-lock-configuration": None,
        "get-bucket-lifecycle-configuration": {"Rules": []},
    }

    def fake_aws(*args):
        return responses[args[1]]

    monkeypatch.setattr("scripts.audit_s3_backup_retention.aws_json", fake_aws)
    report = audit_bucket("backup-bucket", False)
    assert report["versioning"] == "Enabled"
    assert report["object_lock_enabled"] is False
    assert report["mutations_performed"] is False


def test_required_object_lock_fails_when_not_enabled(monkeypatch):
    responses = {
        "get-bucket-versioning": {"Status": "Enabled"},
        "get-object-lock-configuration": None,
    }

    def fake_aws(*args):
        return responses[args[1]]

    monkeypatch.setattr("scripts.audit_s3_backup_retention.aws_json", fake_aws)
    with pytest.raises(RuntimeError, match="Object Lock is required"):
        audit_bucket("backup-bucket", True)


def test_required_object_lock_needs_default_retention(monkeypatch):
    responses = {
        "get-bucket-versioning": {"Status": "Enabled"},
        "get-object-lock-configuration": {
            "ObjectLockConfiguration": {"ObjectLockEnabled": "Enabled"}
        },
    }

    def fake_aws(*args):
        return responses[args[1]]

    monkeypatch.setattr("scripts.audit_s3_backup_retention.aws_json", fake_aws)
    with pytest.raises(RuntimeError, match="no default retention rule"):
        audit_bucket("backup-bucket", True)


def test_required_object_lock_accepts_configured_default_retention(monkeypatch):
    responses = {
        "get-bucket-versioning": {"Status": "Enabled"},
        "get-object-lock-configuration": {
            "ObjectLockConfiguration": {
                "ObjectLockEnabled": "Enabled",
                "Rule": {"DefaultRetention": {"Mode": "COMPLIANCE", "Days": 90}},
            }
        },
        "get-bucket-lifecycle-configuration": {"Rules": []},
    }

    def fake_aws(*args):
        return responses[args[1]]

    monkeypatch.setattr("scripts.audit_s3_backup_retention.aws_json", fake_aws)
    report = audit_bucket("backup-bucket", True)
    assert report["default_object_lock_retention"] == {"Mode": "COMPLIANCE", "Days": 90}
