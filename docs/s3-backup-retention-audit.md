# S3 backup retention configuration audit

The opt-in workflow `.github/workflows/audit-s3-backup-retention.yml` runs weekly and on manual dispatch. It inspects the configured backup bucket using read-only S3 APIs; it never changes bucket settings, uploads/deletes objects, or changes retention.

## Checks and interpretation

- Bucket versioning must be `Enabled`; suspended or absent versioning fails the audit.
- Object Lock status and default retention are reported.
- Set the GitHub environment variable `REQUIRE_S3_OBJECT_LOCK=true` when the recovery policy requires immutable backups. In that mode, the audit fails unless Object Lock is enabled and a default retention rule exists.
- Lifecycle rules that expire current or noncurrent versions, or remove expired delete markers, are reported for human review. The script does not assume that a lifecycle policy is safe merely because it exists.
- A successful audit is not a compliance certification. Confirm lifecycle filters, retention durations, legal holds, KMS key availability, cross-account recovery, and restore procedures against the approved recovery policy.

## Configuration

Use the existing `production-backup` GitHub Actions environment:

| Type | Name | Purpose |
|---|---|---|
| Variable | `ENABLE_SCHEDULED_S3_BACKUPS` | Must be exactly `true` to enable the workflow |
| Variable | `AWS_BACKUP_ROLE_ARN` | OIDC role assumed by GitHub Actions |
| Variable | `AWS_REGION` | Region containing the bucket |
| Variable | `S3_BUCKET` | Backup bucket to audit |
| Variable (optional) | `REQUIRE_S3_OBJECT_LOCK` | Defaults to `false`; set `true` to require Object Lock and default retention |

The role needs only the read-only bucket configuration actions: `s3:GetBucketVersioning`, `s3:GetBucketObjectLockConfiguration`, and `s3:GetLifecycleConfiguration`. Keep the role trust restricted to this repository and the `production-backup` environment. No S3 object read, write, delete, or KMS permissions are needed for this audit.

## Enabling immutable retention

Object Lock must be planned with the bucket owner. Enabling it is a bucket-level decision and can have irreversible or operationally significant consequences. Choose GOVERNANCE or COMPLIANCE mode, duration, legal-hold process, lifecycle behavior, and recovery access deliberately. Do not enable Object Lock or change lifecycle rules solely to make this audit pass. The workflow is disabled until the existing `ENABLE_SCHEDULED_S3_BACKUPS` opt-in is enabled.
