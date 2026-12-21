# Spec 02: Multi-Source Archive & 3-Tier PHI Isolation

## 1. Medallion Storage under `MOA_DATA_ROOT/archive/`
- `bronze/{domain}/{entity}/{YYYY}/{MM}/{sha256}_{nfc_name}`: Append-only immutable raw sources, Notion localized attachments, Figma frame PNGs, Daou emails/attachments, Kakao `.txt` exports.
- `phi-vault/`: Encryption-separated re-identification key store (`0700`, zero web access).
- `silver/{domain}/{contract}/{entity}/ym={YYYY-MM}/part.parquet`: ODCS-validated, PHI-stripped/pseudonymized tables with 7 global/lineage columns (`entity_id`, `country_code`, `currency_code`, `fx_rate_date`, `amount_local`, `amount_reporting_usd`, `_lineage_sha256`).
- `gold/{mart}/period={YYYY-MM}/mart.parquet`: Deterministic Daily Flash, Monthly Pack, and IR Unit Economics marts.
- `vault/`: Chunked Markdown/text from Notion, Figma text layers, PDFs/DOCX/PPTX, Daou approvals, Kakao decision threads.

## 2. PHI Sanitization Rules (`apps/core/phi_gate.py`)
- Drop direct PII columns (`patient_name`, `rrn`, `phone`, `email`, `birth_date`, `diagnosis_name` + Korean equivalents).
- Pseudonymize `patient_id` / `chart_no` using `HMAC-SHA256(PHI_SALT, raw)` -> `pt_<16hex>` so cohort/LTV/revisit analytics remain 100% accurate with 0% PII.
- Redact inline RRN (checksum-verified), mobile numbers, emails, Luhn card numbers, and chart IDs with `[REDACTED_PHI]` in remaining string columns.
- Fail-closed 2nd scan on all report/IR/MCP/messenger outputs.

## 3. Smart Block Index & Deterministic Table Assembler (POC)
- `archive_smart_index_state`, `archive_smart_blocks`, and `archive_smart_fts` (SQLite FTS5 `unicode61`) index workbook table blocks (`Sheet!B2:H15`), PPTX slides/embedded tables (`Slide #N`), PDF pages (`Page #N` via `pypdf` + `_sanitize_text_block`), Markdown/Word `#` heading sections/tables, and image folder context in chunked batches of 15 nodes.
- All Smart Data Engine queries (`POST /api/smart/query`, MCP `smart_data_query`) enforce `resolve_bulk_node_access` (3D RBAC, zero `L0_BRONZE_PHI`, `reauth_fresh` for `L1_CONFIDENTIAL`) before ranking or assembling tables in read-only `:memory:` SQLite, followed by a fail-closed `scan_text_for_phi` check.
- Table normalization (merged-cell `Fill-down`, multi-row header flattening, subtotal separation) operates on ephemeral copies only, preserving original vault sheets intact.
