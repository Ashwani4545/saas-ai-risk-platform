#!/usr/bin/env bash
# Download a selected S3 backup, verify its sidecar, and restore into a disposable PostgreSQL database.
set -Eeuo pipefail
umask 077

: "${S3_BUCKET:?Set S3_BUCKET to the private backup bucket}"
: "${S3_OBJECT_KEY:?Set S3_OBJECT_KEY to the exact .dump object key}"
: "${RESTORE_DATABASE_URL:?Set RESTORE_DATABASE_URL to a disposable PostgreSQL database}"

command -v aws >/dev/null 2>&1 || { echo "AWS CLI v2 is required." >&2; exit 127; }
command -v sha256sum >/dev/null 2>&1 || { echo "sha256sum is required." >&2; exit 127; }
command -v pg_restore >/dev/null 2>&1 || { echo "PostgreSQL client tools (pg_restore) are required." >&2; exit 127; }

if [[ "$S3_OBJECT_KEY" != *.dump || "$S3_OBJECT_KEY" == /* || "$S3_OBJECT_KEY" == *".."* || "$S3_OBJECT_KEY" == *$'\n'* ]]; then
  echo "S3_OBJECT_KEY must be a relative .dump object key without traversal segments." >&2
  exit 2
fi

work_dir="$(mktemp -d "${TMPDIR:-/tmp}/s3-restore-verify.XXXXXX")"
trap 'rm -rf -- "$work_dir"' EXIT
artifact_name="${S3_OBJECT_KEY##*/}"
artifact_file="$work_dir/$artifact_name"
checksum_file="$work_dir/$artifact_name.sha256"

aws s3 cp "s3://$S3_BUCKET/$S3_OBJECT_KEY" "$artifact_file" --only-show-errors
aws s3 cp "s3://$S3_BUCKET/$S3_OBJECT_KEY.sha256" "$checksum_file" --only-show-errors
[[ -s "$artifact_file" && -s "$checksum_file" ]] || {
  echo "Downloaded backup or checksum sidecar is empty." >&2
  exit 1
}
(
  cd "$work_dir"
  sha256sum --check "$artifact_name.sha256"
)
pg_restore --list "$artifact_file" >/dev/null
pg_restore --exit-on-error --no-owner --no-privileges \
  --dbname="$RESTORE_DATABASE_URL" "$artifact_file"
echo "S3 backup checksum and archive validation passed; restore completed into the supplied disposable database."
