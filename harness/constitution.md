# MOA-Mini Constitution (Inviolable 10 Rules)

1. **R1 — 3D Server Authz**: Enforce `Role x EntityScope x Sensitivity` in SQL `WHERE` and backend handlers on every request. Never trust UI visibility.
2. **R2 — Zero PHI Leakage**: `L0_BRONZE_PHI` is never exposed to web, API, search, MCP, or external LLMs. Silver uses HMAC pseudonymization; all exits enforce a fail-closed 2nd PHI scan.
3. **R3 — Deterministic Numbers**: Financial and clinic KPIs are computed deterministically by DuckDB/SQL only. AI proposes mappings, commentary, and patches—never fabricated numbers.
4. **R4 — Pure DOM & Strict CSP**: Use `createElement` and `textContent` only. Zero `innerHTML`, `outerHTML`, `document.write`, `eval`, inline `style=""`, or external CDNs.
5. **R5 — Official Connector Boundaries**: Read-only Notion/Figma/Sheets/BigQuery (`dryRun` cap), Daou IMAP/SMTP, JANDI topic ceiling, official Kakao Biz Channel / `.txt` export. Zero unofficial Kakao bots.
6. **R6 — Sandboxed Self-Evolution**: AI proposals run inside `READ_ONLY` DuckDB (`enable_external_access=false`), pass the 5-Gate Eval, and require HITL approval before `v+1` promotion.
7. **R7 — Circuit Breaker & Hard Caps**: Halt auto-repair after 3 consecutive gate failures (`CircuitBreaker`), max 20 proposals/day, and max 15m nightly batch runtime.
8. **R8 — Immutable IR & Global Schema**: Locked monthly/IR snapshots (`locked_at` + SHA-256 lineage) are immutable. All Silver tables carry the 7 global/lineage columns from Day 1.
9. **R9 — Windows <-> Mac mini Portability**: Use `pathlib.Path`, `unicodedata.normalize("NFC", ...)` filenames, UTF-8 LF line endings, and `MOA_DATA_ROOT` relative paths.
10. **R10 — Hash-Chained Audit & Clean Git**: Log security/data/evolution actions in a SHA-256 chain. Never commit secrets, tokens, `.env`, or real patient/company data.
