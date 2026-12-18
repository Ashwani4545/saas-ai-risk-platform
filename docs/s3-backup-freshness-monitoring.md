# S3 PostgreSQL backup freshness monitoring

The GitHub Actions workflow `.github/workflows/monitor-s3-postgres-backup.yml` checks the latest PostgreSQL archive every six hours and can be started manually. It is opt-in and runs only when the `production-backup` environment variable `ENABLE_SCHEDULED_S3_BACKUPS` is exactly `true`.

## Checks performed

- Lists objects only beneath the configured PostgreSQL backup prefix.
- Selects the newest `risk-platform-YYYYMMDDTHHMMSSZ.dump` archive.
- Requires its adjacent `.sha256` sidecar to exist, be non-empty, and be at least as new as the archive.
- Requires the archive to be non-empty and to have valid 64-character SHA-256 metadata written by the S3 publisher.
- Uses S3 HEAD metadata to confirm the archive and sidecar sizes match the object listing.
- Fails when the newest archive is older than the configured maximum age.

The monitor never downloads backup bodies, connects to PostgreSQL, changes objects, or deletes backups. The restore drill remains responsible for downloading the archive and cryptographically checking its sidecar contents before restore.

## Environment configuration

Use the existing GitHub Actions environment named `production-backup`:

| Type | Name | Purpose |
|---|---|---|
| Variable | `ENABLE_SCHEDULED_S3_BACKUPS` | Set to `true` to enable backup, restore, and freshness workflows |
| Variable | `AWS_BACKUP_ROLE_ARN` | OIDC role assumed by the workflow |
| Variable | `AWS_REGION` | AWS region |
| Variable | `S3_BUCKET` | Private backup bucket |
| Variable (optional) | `S3_PREFIX` | Backup prefix; default `saas-ai-risk-platform/postgres` |
| Variable (optional) | `MAX_BACKUP_AGE_HOURS` | Maximum archive age; default 30, allowed range 1–720 |
| Secret (optional) | `SLACK_WEBHOOK_URL` | Slack incoming webhook for failure alerts |

The role needs `s3:ListBucket` restricted to the configured prefix and `s3:GetObject`/HEAD metadata access for the archive and sidecar keys. S3 HEAD requests use object read metadata authorization; the workflow does not read object bodies. If the bucket uses SSE-KMS, no KMS decrypt permission is needed for metadata-only checks. Keep the role trust restricted to this repository and the `production-backup` environment.

A failed check creates a failed GitHub Actions run and a diagnostic step summary. If the optional Slack webhook is configured, the workflow also posts a failure alert. GitHub Actions notification preferences still apply. The default 30-hour threshold allows a daily 02:30 UTC backup some scheduling and transient retry margin; tune it to your approved RPO.

This workflow reports freshness and publication completeness, not archive restorability. Continue running the separate manual restore verification drill and periodically validate application-level tenant and audit integrity.
