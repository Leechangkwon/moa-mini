# MOA-Mini (Mac mini Standalone Edition for Zeronate)

`MOA-Mini` is a clean-slate, cross-platform (Windows dev/test -> Apple Silicon Mac mini production) self-evolving enterprise archive, hospital/executive reporting, unified messenger, and investor IR Data Room platform.

## Quick Run (Sprint 1 Local Prototype)

Start the local Strict-CSP web console from `e:\moa-mini` (auto-seeds 100% synthetic Bronze/Silver/FTS5 data in `./data`):

```powershell
cd e:\moa-mini
python -m apps.web.server
```

Open `http://127.0.0.1:8787` in a browser. Local synthetic demo accounts (default password `MoaMiniDemo!2026`):

| User ID | Role | Scope Highlights |
| --- | --- | --- |
| `admin` | `SuperAdmin` | Full governance + fresh re-auth for `L1` & IR lock |
| `ceo` | `Executive` | Full reports, `/evolve` promote, IR snapshot lock |
| `gangnam_lead` | `ClinicLead` | `KR_TU_GANGNAM` `L2` + `L3` only (no `JP_TOKYO_01`, no `L1`, no `/ir`) |
| `hq_ops` | `HqManager` | Multi-entity `dental`/`mso`/`ir` + `/evolve` promote |
| `staff_gn` | `Staff` | `KR_TU_GANGNAM` `L2` + `L3` |
| `investor_vc` | `Investor` | Locked & published `L4_IR_PUBLISHED` only (`/ir`, filtered `/archive`) |
| `partner_design` | `ExternalPartner` | Explicit `item_acl_grants` items only |

## Verification Commands (Windows)

```powershell
python e:\moa-mini\harness\runner.py
node e:\moa-mini\harness\gates\06_browser_modern.mjs
pytest e:\moa-mini\tests -v
```

## Directory Layout

- `harness/` — Guidance-as-Code constitution, standards matrix, domain skills, specs, ADRs, synthetic fixtures, and 6 deterministic verification gates.
- `contracts/` — Machine-readable ODCS data contracts, KPI glossary, and baseline compound memories.
- `apps/core/` — Core governance modules (`paths`, `authz`, `phi_gate`, `odcs`, `eval_gate`).
- `apps/db/` — SQLite WAL + FTS5 schema, `scrypt` authentication with 5-strike lockout, and synthetic seed.
- `apps/archive/` — Medallion Bronze -> Silver/Vault scanner and zero-leak FTS5/BM25 search.
- `apps/reports/` — Clinic Daily Flash, MSO Monthly Board, and Multilingual (`ko`/`en`/`ja`) & Multi-Currency (`KRW`/`USD`) IR Data Room.
- `apps/evolve/` — Self-evolution signal queue, 5-Gate Shadow Eval, 3-strike CircuitBreaker, HITL memory promotion, and bounded nightly worker (`apps.evolve.worker`).
- `apps/connectors/` — Official read-only connectors (`Notion`, `Figma` with Loop D mismatch detection, `DaouOffice` IMAP/SMTP), `JANDI` 5 slash commands with Topic Ceiling, `KakaoTalk` `.txt` export parser, and Official `Kakao Biz Channel` 1:1 OTP skill.
- `apps/mcp/` — OAuth 2.1 + PKCE (`S256`) and scoped 6-tool FastMCP adapter (`archive_search`, `kpi_query`, `report_snapshot_get`, `feedback_submit`, `evolve_status_list`, `ir_lineage_verify`) over `/api/mcp/rpc`.
- `apps/ops/` — Portable `export-seed` / `import-seed` bundle (`0%` PHI/synthetic rows), online SQLite verified backup, and Investor DD Evidence + SBOM generator (`docs/INVESTOR-DD-SECURITY.md`, `docs/LICENSES.md`).
- `deploy/macmini/` — 30-minute Apple Silicon Mac mini provisioning kit (`setup-macmini.sh`, `postgres_schema.sql`, `Caddyfile`, `launchd` plists, `restic-backup.sh`, `RUNBOOK.md`).
- `apps/web/` & `web/` — Strict-CSP HTML5 shell (`/login`, `/invite`, `/archive`, `/reports`, `/evolve`, `/messenger`, `/ir`) with monotonic TOTP, `__Host-` production cookies, and `visual-ir-v3` tokens.
- `tests/` — Deterministic `pytest` suite covering Sprint 0 core + Sprint 1 vertical slice + Sprint 2 connectors/MCP + Sprint 3 production ops.
