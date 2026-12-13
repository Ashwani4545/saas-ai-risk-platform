#!/usr/bin/env bash
# Create a compressed, checksummed PostgreSQL backup using pg_dump custom format.
set -Eeuo pipefail
umask 077

: "${DATABASE_URL:?Set DATABASE_URL to the PostgreSQL connection string}"
BACKUP_DIR="${BACKUP_DIR:-./backups}"
mkdir -p "$BACKUP_DIR"
command -v pg_dump >/dev/null 2>&1 || { echo "pg_dump is required (install PostgreSQL client tools)." >&2; exit 127; }
command -v sha256sum >/dev/null 2>&1 || { echo "sha256sum is required." >&2; exit 127; }

timestamp="$(date -u +%Y%m%dT%H%M%SZ)"
backup_file="$BACKUP_DIR/risk-platform-$timestamp.dump"
temporary_file="$backup_file.tmp"
checksum_file="$backup_file.sha256"
temporary_checksum="$checksum_file.tmp"

cleanup() { rm -f "$temporary_file" "$temporary_checksum"; }
trap cleanup EXIT

pg_dump --dbname="$DATABASE_URL" --format=custom --no-owner --file="$temporary_file"
test -s "$temporary_file"
pg_restore --list "$temporary_file" >/dev/null
(
  cd "$BACKUP_DIR"
  sha256sum "$(basename "$temporary_file")" > "$(basename "$temporary_checksum")"
)
mv "$temporary_file" "$backup_file"
mv "$temporary_checksum" "$checksum_file"
trap - EXIT

echo "Backup created and archive-validated: $backup_file"
echo "SHA-256: $checksum_file"
