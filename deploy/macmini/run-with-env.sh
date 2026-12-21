#!/usr/bin/env bash
set -euo pipefail

# Safely load /opt/moa-mini/.env (0600 enforced) before launching launchd services.
APP_DIR="${MOA_APP_DIR:-/opt/moa-mini}"
ENV_FILE="${MOA_ENV_FILE:-$APP_DIR/.env}"

if [[ ! -f "$ENV_FILE" ]]; then
  echo "ERROR: Required env file not found: $ENV_FILE" >&2
  exit 1
fi

PERMS="$(stat -f '%Lp' "$ENV_FILE" 2>/dev/null || stat -c '%a' "$ENV_FILE" 2>/dev/null || echo '')"
if [[ -n "$PERMS" && "$PERMS" != "600" && "$PERMS" != "400" ]]; then
  echo "ERROR: $ENV_FILE permissions must be 0600 or 0400 (got $PERMS)" >&2
  exit 1
fi

set -a
# shellcheck disable=SC1090
source "$ENV_FILE"
set +a

if [[ $# -lt 1 ]]; then
  echo "ERROR: Usage: run-with-env.sh <command> [args...]" >&2
  exit 1
fi

exec "$@"
