#!/usr/bin/env bash
# Destructive restore: replaces objects in the target database from a custom dump.
set -Eeuo pipefail
umask 077

: "${DATABASE_URL:?Set DATABASE_URL to the PostgreSQL target connection string}"
: "${BACKUP_FILE:?Set BACKUP_FILE to the .dump file to restore}"
if [[ "${RESTORE_CONFIRM:-}" != "YES_I_UNDERSTAND_THIS_REPLACES_DATABASE_OBJECTS" ]]; then
  echo "Refusing restore. Set RESTORE_CONFIRM=YES_I_UNDERSTAND_THIS_REPLACES_DATABASE_OBJECTS to proceed." >&2
  exit 2
fi
[[ -f "$BACKUP_FILE" && -s "$BACKUP_FILE" ]] || { echo "Backup file is missing or empty: $BACKUP_FILE" >&2; exit 2; }
command -v pg_restore >/dev/null 2>&1 || { echo "pg_restore is required (install PostgreSQL client tools)." >&2; exit 127; }

if [[ -f "$BACKUP_FILE.sha256" ]]; then
  (cd "$(dirname "$BACKUP_FILE")" && sha256sum --check "$(basename "$BACKUP_FILE").sha256")
else
  echo "Warning: no adjacent SHA-256 file; integrity checksum was not verified." >&2
fi

pg_restore --list "$BACKUP_FILE" >/dev/null
pg_restore --dbname="$DATABASE_URL" --clean --if-exists --no-owner --exit-on-error "$BACKUP_FILE"
echo "Restore completed. Run application and tenant-integrity checks before returning traffic."
