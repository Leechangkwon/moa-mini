# MOA-Mini Mac mini Production Runbook (Jan 4 Onboarding)

## 1. Pre-Flight Checklist (Windows -> Mac mini Transfer)
1. On Windows (`e:\moa-mini`): run `just verify` (`6/6` harness gates + `pytest` pass).
2. Export clean knowledge bundle (0% synthetic patient/billing data):
   ```powershell
   python -m apps.ops.seed_bundle export .\moa-seed-bundle.json
   ```
3. Copy repository + `moa-seed-bundle.json` (never `.env` or `./data`) to Mac mini `/opt/moa-mini`.

## 2. 30-Minute Mac mini Provisioning
1. Run `bash /opt/moa-mini/deploy/macmini/setup-macmini.sh`.
2. Create `/opt/moa-mini/.env` from `.env.example` with fresh 32-byte random `PHI_SALT_HEX`, `MOA_WORKER_TOKEN`, `MOA_DEV_LOCALHOST=0`, `MOA_COOKIE_SECURE=1`, and official connector tokens.
3. Start Caddy with `/opt/moa-mini/deploy/macmini/Caddyfile` behind Tailscale HTTPS.

## 3. Nightly Batch & Disaster Recovery Drill
- Launchd triggers `02:30` daily:
  1. `python -m apps.evolve.worker` (max 20 proposals/day, 15m cap, 3-strike CircuitBreaker -> `blocked-*.md`)
  2. `python -m apps.ops.backup` (online backup + `PRAGMA integrity_check` + SHA-256 `verify_audit_chain()`)
  3. `deploy/macmini/restic-backup.sh` (encrypted off-host snapshot + 10% read verification)
- Monthly DR check: restore latest `restic` snapshot into a temporary directory and assert `PRAGMA integrity_check == "ok"` and `verify_audit_chain()["valid"] == True`.
