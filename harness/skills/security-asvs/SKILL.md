---
name: security-asvs
description: >-
  Enforces OWASP ASVS L2, 3D server authz, zero PHI leakage, parameterized SQL,
  safe file path joining, and LLM Top 10 protections. Use when touching auth,
  authz, file paths, DB queries, connectors, webhooks, MCP tools, or LLMs.
---

# Skill: Security & OWASP ASVS L2 + LLM Top 10 (`security-asvs`)

## When to Load
Load when touching authentication, authorization, file paths, database queries, connectors, webhooks, MCP tools, or LLM integrations.

## Non-Negotiable Rules
1. Enforce 3D Authz (`Role x EntityScope x Sensitivity`) in SQL `WHERE` clauses (`apps/core/authz.py`), never UI-only.
2. Block `L0_BRONZE_PHI` everywhere outside the ingestion worker; require `reauth_fresh` for `L1_CONFIDENTIAL` and snapshot locks.
3. Parameterize all SQL queries; forbid `format!`/f-string SQL, `eval()`, `exec()`, `shell=True`, `os.system()`, and auto-redirects on outbound HTTP.
4. Normalize file names to NFC and enforce `safe_join(root, rel)` to block `..` and symlink escapes.
5. Block `L0`/`L1` data from external cloud LLMs; run AI SQL patches only in `READ_ONLY` DuckDB with `enable_external_access=false`.
6. Verify package names in official registries (prevent Slopsquatting), audit third-party MCP servers/skills before enabling, forbid unofficial OAuth token extraction, and enforce `trust_remote_code=False` + `safetensors` on local model weights.

## Verification
Run `python harness/gates/02_security_asvs.py`, `03_phi_leak_gate.py`, and `04_authz_matrix_gate.py`.
