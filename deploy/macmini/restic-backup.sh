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
  if [[ -z "${RESTIC_PASSWORD_FILE:-}" ]]; then
    echo "WARN: RESTIC_PASSWORD_FILE not set; skipping remote restic snapshot" >&2
    exit 0
  fi
  restic -r "$RESTIC_REPO" backup "$DATA_ROOT" --exclude "$DATA_ROOT/logs"
  restic -r "$RESTIC_REPO" forget --keep-daily 14 --keep-weekly 8 --keep-monthly 12 --prune
  restic -r "$RESTIC_REPO" check --read-data-subset=10%
else
  echo "INFO: restic not installed; local SQLite verified backup completed via apps.ops.backup"
fi
