"""Tests for S3 PostgreSQL backup freshness and completeness checks."""
from datetime import datetime, timedelta, timezone

import pytest

from scripts.check_s3_backup_freshness import (
    select_latest_backup,
    validate_head_metadata,
)


NOW = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)


def item(key, modified, size=100):
    return {"Key": key, "LastModified": modified, "Size": size}


def pair(timestamp="20261218T020000Z", modified=None, sidecar_modified=None):
    modified = modified or NOW - timedelta(hours=10)
    sidecar_modified = sidecar_modified or modified
    key = f"saas-ai-risk-platform/postgres/risk-platform-{timestamp}.dump"
    return [
        item(key, modified, 4096),
        item(key + ".sha256", sidecar_modified, 90),
    ]


def test_accepts_fresh_backup_with_nonempty_checksum_sidecar():
    result = select_latest_backup(pair(), "saas-ai-risk-platform/postgres", NOW, 30)
    assert result["status"] if "status" in result else result["key"].endswith(".dump")
    assert result["age_hours"] == 10
    assert result["checksum_size_bytes"] == 90


def test_selects_newest_backup_not_lexicographic_unrelated_objects():
    objects = pair("20261217T020000Z", NOW - timedelta(hours=20))
    objects += pair("20261218T020000Z", NOW - timedelta(hours=4))
    objects.append(item("saas-ai-risk-platform/postgres/readme.txt", NOW, 1))
    result = select_latest_backup(objects, "saas-ai-risk-platform/postgres", NOW, 30)
    assert "20261218T020000Z" in result["key"]
    assert result["age_hours"] == 4


def test_fails_when_latest_backup_has_no_checksum_sidecar():
    objects = pair("20261217T020000Z", NOW - timedelta(hours=20))
    newest = item(
        "saas-ai-risk-platform/postgres/risk-platform-20261218T020000Z.dump",
        NOW - timedelta(hours=2),
        1024,
    )
    with pytest.raises(RuntimeError, match="missing its checksum sidecar"):
        select_latest_backup(
            objects + [newest], "saas-ai-risk-platform/postgres", NOW, 30
        )


def test_fails_when_backup_is_stale():
    objects = pair(modified=NOW - timedelta(hours=31))
    with pytest.raises(RuntimeError, match="stale"):
        select_latest_backup(objects, "saas-ai-risk-platform/postgres", NOW, 30)


def test_fails_when_backup_or_sidecar_is_empty():
    objects = pair()
    objects[0]["Size"] = 0
    with pytest.raises(RuntimeError, match="backup is empty"):
        select_latest_backup(objects, "saas-ai-risk-platform/postgres", NOW, 30)


def test_fails_when_checksum_sidecar_predates_backup():
    objects = pair(
        modified=NOW - timedelta(hours=2),
        sidecar_modified=NOW - timedelta(hours=3),
    )
    with pytest.raises(RuntimeError, match="sidecar is older"):
        select_latest_backup(objects, "saas-ai-risk-platform/postgres", NOW, 30)


def test_requires_valid_publisher_sha256_metadata():
    validate_head_metadata(
        {"ContentLength": 4096, "Metadata": {"sha256": "a" * 64}},
        4096,
        "backup.dump",
    )
    with pytest.raises(RuntimeError, match="valid SHA-256 metadata"):
        validate_head_metadata(
            {"ContentLength": 4096, "Metadata": {}}, 4096, "backup.dump"
        )
