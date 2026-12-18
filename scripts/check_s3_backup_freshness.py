#!/usr/bin/env python3
"""Check that the newest PostgreSQL backup and checksum sidecar are fresh in S3.

Only S3 object metadata is inspected. Backup bodies are never downloaded.
"""
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone

BACKUP_NAME = re.compile(r"^risk-platform-\d{8}T\d{6}Z\.dump$")
SHA256 = re.compile(r"^[0-9a-f]{64}$")


def parse_timestamp(value):
    if isinstance(value, datetime):
        parsed = value
    else:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def select_latest_backup(objects, prefix, now, max_age_hours):
    prefix = prefix.strip("/")
    object_prefix = f"{prefix}/" if prefix else ""
    dumps = [
        item for item in objects
        if str(item.get("Key", "")).startswith(object_prefix)
        and BACKUP_NAME.fullmatch(str(item.get("Key", "")).rsplit("/", 1)[-1])
    ]
    if not dumps:
        raise RuntimeError(f"no PostgreSQL backup archive found under prefix {object_prefix!r}")

    latest = max(dumps, key=lambda item: parse_timestamp(item["LastModified"]))
    key = latest["Key"]
    sidecar_key = key + ".sha256"
    sidecars = {item.get("Key"): item for item in objects}
    sidecar = sidecars.get(sidecar_key)
    if sidecar is None:
        raise RuntimeError(f"latest backup is missing its checksum sidecar: {sidecar_key}")
    if int(latest.get("Size", 0)) <= 0:
        raise RuntimeError(f"latest backup is empty: {key}")
    if int(sidecar.get("Size", 0)) <= 0:
        raise RuntimeError(f"backup checksum sidecar is empty: {sidecar_key}")

    backup_time = parse_timestamp(latest["LastModified"])
    sidecar_time = parse_timestamp(sidecar["LastModified"])
    if sidecar_time < backup_time:
        raise RuntimeError("checksum sidecar is older than its backup archive")

    current_time = parse_timestamp(now)
    age = current_time - backup_time
    if age < timedelta(minutes=-5):
        raise RuntimeError("backup LastModified timestamp is unexpectedly in the future")
    if age > timedelta(hours=max_age_hours):
        raise RuntimeError(
            f"latest backup is stale: age={age.total_seconds() / 3600:.2f} hours, "
            f"maximum={max_age_hours} hours"
        )

    return {
        "key": key,
        "checksum_key": sidecar_key,
        "last_modified": backup_time.isoformat(),
        "age_hours": round(max(age.total_seconds(), 0) / 3600, 2),
        "size_bytes": int(latest["Size"]),
        "checksum_size_bytes": int(sidecar["Size"]),
        "max_age_hours": max_age_hours,
    }


def validate_head_metadata(head, expected_size, key):
    if int(head.get("ContentLength", 0)) != int(expected_size):
        raise RuntimeError(f"S3 HEAD size does not match listing for {key}")
    digest = str(head.get("Metadata", {}).get("sha256", "")).lower()
    if not SHA256.fullmatch(digest):
        raise RuntimeError(f"backup object is missing valid SHA-256 metadata: {key}")


def aws_json(*args):
    completed = subprocess.run(
        ["aws", *args, "--output", "json"],
        check=True,
        capture_output=True,
        text=True,
        timeout=90,
    )
    return json.loads(completed.stdout or "{}")


def main():
    bucket = os.environ.get("S3_BUCKET", "").strip()
    region = os.environ.get("AWS_REGION", "").strip()
    prefix = os.environ.get("S3_PREFIX", "saas-ai-risk-platform/postgres").strip("/")
    try:
        max_age_hours = int(os.environ.get("MAX_BACKUP_AGE_HOURS", "30"))
    except ValueError:
        print("MAX_BACKUP_AGE_HOURS must be a positive integer", file=sys.stderr)
        return 2
    if not bucket or not region:
        print("S3_BUCKET and AWS_REGION are required", file=sys.stderr)
        return 2
    if max_age_hours < 1 or max_age_hours > 24 * 30:
        print("MAX_BACKUP_AGE_HOURS must be between 1 and 720", file=sys.stderr)
        return 2

    try:
        listing = aws_json(
            "s3api", "list-objects-v2", "--bucket", bucket,
            "--prefix", f"{prefix}/" if prefix else "",
        )
        objects = listing.get("Contents") or []
        summary = select_latest_backup(
            objects, prefix, datetime.now(timezone.utc), max_age_hours
        )
        archive_head = aws_json(
            "s3api", "head-object", "--bucket", bucket, "--key", summary["key"]
        )
        validate_head_metadata(archive_head, summary["size_bytes"], summary["key"])
        sidecar_head = aws_json(
            "s3api", "head-object", "--bucket", bucket, "--key", summary["checksum_key"]
        )
        if int(sidecar_head.get("ContentLength", 0)) != summary["checksum_size_bytes"]:
            raise RuntimeError("S3 HEAD size does not match checksum sidecar listing")
        summary.update({"status": "fresh", "bucket": bucket, "prefix": prefix})
    except (RuntimeError, ValueError, KeyError, subprocess.SubprocessError, json.JSONDecodeError) as exc:
        print(f"S3 BACKUP FRESHNESS CHECK FAILED: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1

    print(json.dumps(summary, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
