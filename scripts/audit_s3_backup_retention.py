#!/usr/bin/env python3
"""Read-only audit of S3 backup versioning, Object Lock, and lifecycle policy."""
import json
import os
import subprocess
import sys


def aws_json(*args):
    result = subprocess.run(
        ["aws", *args, "--output", "json"],
        check=False,
        capture_output=True,
        text=True,
        timeout=60,
    )
    if result.returncode:
        message = (result.stderr or result.stdout or "").strip()
        if "ObjectLockConfigurationNotFoundError" in message:
            return None
        if "NoSuchLifecycleConfiguration" in message:
            return None
        raise RuntimeError(message or f"AWS CLI failed: {' '.join(args)}")
    return json.loads(result.stdout or "{}")


def lifecycle_expiration_rules(configuration):
    findings = []
    for rule in (configuration or {}).get("Rules", []):
        actions = []
        if rule.get("Expiration"):
            actions.append("current-version expiration")
        if rule.get("NoncurrentVersionExpiration"):
            actions.append("noncurrent-version expiration")
        if rule.get("ExpiredObjectDeleteMarker"):
            actions.append("expired delete-marker cleanup")
        if actions:
            findings.append({
                "id": rule.get("ID", "(unnamed)"),
                "status": rule.get("Status", "Unknown"),
                "actions": actions,
            })
    return findings


def audit_bucket(bucket, require_object_lock):
    versioning = aws_json("s3api", "get-bucket-versioning", "--bucket", bucket) or {}
    status = versioning.get("Status", "Disabled")
    if status != "Enabled":
        raise RuntimeError(
            f"S3 bucket versioning must be Enabled; observed {status!r}"
        )

    lock = aws_json(
        "s3api", "get-object-lock-configuration", "--bucket", bucket
    )
    lock_enabled = bool(lock and lock.get("ObjectLockConfiguration", {}).get("ObjectLockEnabled") == "Enabled")
    retention = None
    if lock_enabled:
        retention = lock.get("ObjectLockConfiguration", {}).get("Rule", {}).get("DefaultRetention")

    if require_object_lock and not lock_enabled:
        raise RuntimeError(
            "Object Lock is required but is not enabled/configured on this bucket. "
            "Enable and configure it deliberately with the bucket owner; this audit never changes bucket settings."
        )
    if require_object_lock and not retention:
        raise RuntimeError(
            "Object Lock is enabled but no default retention rule is configured. "
            "Configure an approved default retention period before requiring immutable backups."
        )

    lifecycle = aws_json(
        "s3api", "get-bucket-lifecycle-configuration", "--bucket", bucket
    )
    expiration_rules = lifecycle_expiration_rules(lifecycle)
    warnings = []
    if expiration_rules:
        warnings.append(
            "Lifecycle expiration actions were found. Review filters, version behavior, "
            "Object Lock retention, and recovery objectives before treating retention as safe."
        )
    else:
        warnings.append(
            "No lifecycle expiration actions were found in the returned policy; "
            "confirm that this matches the organization's approved retention schedule."
        )

    return {
        "bucket": bucket,
        "versioning": status,
        "object_lock_enabled": lock_enabled,
        "default_object_lock_retention": retention,
        "lifecycle_rule_count": len((lifecycle or {}).get("Rules", [])),
        "lifecycle_expiration_rules": expiration_rules,
        "require_object_lock": require_object_lock,
        "warnings": warnings,
        "mutations_performed": False,
    }


def main():
    bucket = os.environ.get("S3_BUCKET", "").strip()
    require_lock = os.environ.get("REQUIRE_S3_OBJECT_LOCK", "false").lower() == "true"
    if not bucket:
        print("S3_BUCKET is required", file=sys.stderr)
        return 2
    try:
        report = audit_bucket(bucket, require_lock)
    except (RuntimeError, ValueError, KeyError, subprocess.SubprocessError, json.JSONDecodeError) as exc:
        print(f"S3 BACKUP RETENTION AUDIT FAILED: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
