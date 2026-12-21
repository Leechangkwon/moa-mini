# Spec 01: 3-Dimensional Authz & Multi-Tier Login

## 1. Access Decision Formula
`allowed = Role (7) ∩ EntityScope (multi-entity/domain) ∩ Sensitivity (L0..L4)`

## 2. Roles
- `SUPER_ADMIN`, `EXECUTIVE`, `CLINIC_LEAD`, `HQ_MANAGER`, `STAFF`, `INVESTOR` (mandatory `expires_at`), `EXTERNAL_PARTNER` (explicit `item_acl_grants`).

## 3. Sensitivity Levels (Restrictiveness Order)
1. `L0_BRONZE_PHI` — Raw EMR/patient files. Blocked for ALL web/API/search/MCP/external LLM callers.
2. `L1_CONFIDENTIAL` — Payroll, HR, M&A/contracts, draft IR. `SUPER_ADMIN` or `EXECUTIVE` (with 15m `reauth_fresh`), or `HQ_MANAGER` with explicit `"confidential"` domain grant.
3. `L2_ENTITY_RESTRICTED` — Clinic P&L, consent rates, clinic meetings. Requires `entity_id` match + domain scope.
4. `L3_INTERNAL` — SOPs, public Notion wikis, Figma design system. All internal employees (`SUPER_ADMIN`..`STAFF`).
5. `L4_IR_PUBLISHED` — Locked & published IR packs. `SUPER_ADMIN`, `EXECUTIVE`, `HQ_MANAGER`, and active `INVESTOR` (only when `is_locked && is_ir_published && action == "read"`).

## 4. Special Boundaries
- **JANDI Topic Ceiling**: Output in a shared topic is capped by `min(caller_max_sensitivity, topic_max_sensitivity)`; restricted hits return a link-only notice instead of numbers.
- **Zero-Leak Retrieval**: SQL `WHERE` filters out unauthorized entities/sensitivities before any vector/FTS/AI context assembly.
- **Login**: Current stdlib runtime uses `hashlib.scrypt` (`N=16384, r=8, p=1`) + monotonic single-use TOTP + invite-only registration + 5-strike 10m lockout; Argon2id (`argon2-cffi`) and WebAuthn Passkeys are planned upgrades.
