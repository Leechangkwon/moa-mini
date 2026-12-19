# MOA-Mini Investor Technical & Security Due Diligence Package

- **Generated At (UTC)**: `2026-12-16T14:51:33.983109+00:00`
- **Platform**: `MOA-Mini` (Mac mini Standalone Edition for Zeronate)
- **Harness Status**: `6/6 PASS` (`overall_passed=True`)
- **Standards Matrix**: `41` adopted/policy rules across Modern Web Guidance, OWASP ASVS L2, OWASP LLM Top 10, ODCS, OpenLineage, IBCS, and UI/UX
- **Audit Hash Chain**: `valid=True` (`2` immutable SHA-256 linked records)

## 1. Seven-Layer Security & Compliance Architecture
1. **3-Dimensional Server Authorization (`Role x EntityScope x Sensitivity`)**: Enforced in SQL `WHERE` predicates (`build_visible_where_clause`) and backend handlers prior to retrieval (`Zero-Leak Retrieval`).
2. **3-Tier PHI Isolation (`Bronze -> Silver/Vault -> Gold`)**: Raw EMR/patient data stays strictly in `0700` `bronze/` & `phi-vault/`. Silver uses HMAC-SHA256 pseudonymization (`pt_<16hex>`), and all web/API/IR/messenger/MCP exits enforce a fail-closed 2nd PHI scan.
3. **Deterministic KPI Ledger (R3)**: All clinic and MSO financial figures come strictly from ODCS-validated Silver/Gold SQL aggregations; AI only proposes patches evaluated by the 5-Gate Shadow Eval.
4. **Pure DOM & Strict CSP (R4)**: `default-src 'self'`, `object-src 'none'`, `frame-ancestors 'none'`, zero unsafe DOM HTML sinks / inline `<script>` / inline DOM styles, plus `__Host-` HTTPS cookies, `Origin`/`Sec-Fetch-Site` checks, and CSRF tokens.
5. **Multi-Tier Authentication**: `scrypt` / Argon2id password hashing with dummy-hash timing equalization, 5-strike 10-minute lockout, monotonic single-use RFC 6238 TOTP, invite-only registration, and 15-minute step-up re-authentication for `L1` and IR locking.
6. **Official Connector & AI Boundaries**: Read-only Notion/Figma/Daou IMAP, JANDI Topic Ceiling (`min(caller, topic)`), zero unofficial Kakao bots (`.txt` export + official Kakao Biz 1:1 OTP skill), and OAuth 2.1 + PKCE (`S256`) 6-tool FastMCP.
7. **Global Data Residency (PIPA · HIPAA · GDPR · Japan APPI)**: Raw regional `bronze/` PHI remains local to the jurisdiction; only de-identified Silver/Gold aggregates synchronize to the HQ hub.

## 2. Deterministic Verification Gate Scorecard
| Gate | Status | Verified Metrics |
| --- | --- | --- |
| `01_lint_types` | PASS | `{"checked_py": 53, "checked_js": 3, "notes": ["optional_tool_skipped:ruff"]}` |
| `02_security_asvs` | PASS | `{"py_scanned": 40, "js_scanned": 2, "guidance_rows": 41, "notes": ["optional_tool_skipped:bandit"]}` |
| `03_phi_leak_gate` | PASS | `{"records_tested": 500, "leaked_substrings": 0, "scanner_hits": 0}` |
| `04_authz_matrix_gate` | PASS | `{"cases_checked": 44}` |
| `05_odcs_ibcs_eval` | PASS | `{"contracts_validated": 2, "dq_checks_passed": 62, "adversarial_blocks_verified": 3}` |
| `06_browser_modern` | PASS | `{"files_checked": ["web/assets/app.js", "web/assets/shell.js", "web/assets/tokens.css"], "anchors_verified": 16}` |

## 3. Locked & Published IR Data Room Lineage
| Snapshot ID | Period | Locale / Currency | Locked At (UTC) | Source Silver SHA-256 Prefixes |
| --- | --- | --- | --- | --- |
| `ir_2026-04_ja_USD_v1` | `2026-04` | `ja/USD` | `2026-12-16T14:51:33.916666+00:00` | `aaaaaaaaaaaa, dddddddddddd` |
| `ir_2026-04_en_USD_v1` | `2026-04` | `en/USD` | `2026-12-16T14:51:33.908662+00:00` | `aaaaaaaaaaaa, dddddddddddd` |
| `ir_2026-04_ko_KRW_v1` | `2026-04` | `ko/KRW` | `2026-12-16T14:51:33.901493+00:00` | `aaaaaaaaaaaa, dddddddddddd` |
