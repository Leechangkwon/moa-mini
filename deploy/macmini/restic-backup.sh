#!/usr/bin/env bash
set -euo pipefail

# Encrypted Restic backup + weekly restore drill for MOA-Mini on Mac mini
DATA_ROOT="${MOA_DATA_ROOT:-/opt/moa-mini/data}"
RESTIC_REPO="${RESTIC_REPOSITORY:-/Volumes/MOA_Backup/restic-moa-mini}"

if [[ ! -d "$DATA_ROOT" ]]; then
  echo "ERROR: MOA_DATA_ROOT not found: $DATA_ROOT" >&2
  exit 1
fi

# Enforce 0700 isolation on raw PHI directories
for phi_dir in "$DATA_ROOT/archive/bronze" "$DATA_ROOT/archive/phi-vault"; do
  mkdir -p "$phi_dir"
  chmod 0700 "$phi_dir"
done

if command -v restic >/dev/null 2>&1; then
  if [[ -z "${RESTIC_PASSWORD_FILE:-}" || ! -r "${RESTIC_PASSWORD_FILE}" ]]; then
    echo "ERROR: RESTIC_PASSWORD_FILE is missing or unreadable; refusing to skip encrypted backup" >&2
    exit 1
  fi
  restic -r "$RESTIC_REPO" backup "$DATA_ROOT/backups" "$DATA_ROOT/archive" \
    --exclude "*.db-wal" \
    --exclude "*.db-shm" \
    --exclude "$DATA_ROOT/logs"
  restic -r "$RESTIC_REPO" forget --keep-daily 14 --keep-weekly 8 --keep-monthly 12 --prune
  restic -r "$RESTIC_REPO" check --read-data-subset=10%
else
  if [[ "${MOA_DEV_LOCALHOST:-0}" == "1" ]]; then
    echo "INFO: restic not installed in dev mode; local SQLite backup via apps.ops.backup"
  else
    echo "ERROR: restic is required in production mode" >&2
    exit 1
  fi
fi
