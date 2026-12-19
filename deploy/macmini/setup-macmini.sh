#!/usr/bin/env bash
set -euo pipefail

# 30-Minute Apple Silicon Mac mini Setup Script for MOA-Mini
APP_DIR="${MOA_APP_DIR:-/opt/moa-mini}"
DATA_ROOT="${MOA_DATA_ROOT:-$APP_DIR/data}"

echo "== [1/6] Checking Homebrew & core packages =="
if ! command -v brew >/dev/null 2>&1; then
  echo "Install Homebrew first: https://brew.sh" >&2
  exit 1
fi
brew install python@3.12 uv postgresql@16 pgvector caddy restic just

echo "== [2/6] Initializing Python .venv via uv =="
cd "$APP_DIR"
uv venv .venv --python 3.12
uv pip install --python .venv/bin/python -e ".[postgres,connectors]"

echo "== [3/6] Enforcing 0700 PHI Vault Isolation =="
mkdir -p "$DATA_ROOT/archive/bronze" "$DATA_ROOT/archive/phi-vault" "$DATA_ROOT/archive/silver" "$DATA_ROOT/archive/gold" "$DATA_ROOT/archive/vault" "$DATA_ROOT/logs"
chmod 0700 "$DATA_ROOT/archive/bronze" "$DATA_ROOT/archive/phi-vault"

echo "== [4/6] Configuring PostgreSQL 16 + pgvector =="
brew services start postgresql@16
createdb moa_mini || true
psql -d moa_mini -f "$APP_DIR/deploy/macmini/postgres_schema.sql"

echo "== [5/6] Optional Seed Bundle Import =="
if [[ -f "$APP_DIR/moa-seed-bundle.json" ]]; then
  .venv/bin/python -m apps.ops.seed_bundle import "$APP_DIR/moa-seed-bundle.json"
fi

echo "== [6/6] Registering launchd Daemons =="
cp "$APP_DIR/deploy/macmini/com.zeronate.moamini.server.plist" "$HOME/Library/LaunchAgents/"
cp "$APP_DIR/deploy/macmini/com.zeronate.moamini.nightly.plist" "$HOME/Library/LaunchAgents/"
launchctl unload "$HOME/Library/LaunchAgents/com.zeronate.moamini.server.plist" 2>/dev/null || true
launchctl load "$HOME/Library/LaunchAgents/com.zeronate.moamini.server.plist"
launchctl unload "$HOME/Library/LaunchAgents/com.zeronate.moamini.nightly.plist" 2>/dev/null || true
launchctl load "$HOME/Library/LaunchAgents/com.zeronate.moamini.nightly.plist"

echo "MOA-Mini Mac mini setup completed. Verify with: just verify"
