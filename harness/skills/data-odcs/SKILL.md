---
name: data-odcs
description: >-
  Enforces Bitol ODCS data contracts, 7 global/lineage columns, dbt-style SQL CTEs,
  and safe DQ identity checks. Use when adding or evolving data connectors, Parquet
  schemas, SQL assets, or DQ rules in MOA-Mini.
---

# Skill: Data Contracts & ODCS + OpenLineage (`data-odcs`)

## When to Load
Load when adding or evolving data connectors, Parquet schemas, SQL assets, or DQ rules.

## Non-Negotiable Rules
1. Define every Bronze-to-Silver dataset in `contracts/schemas/*.odcs.yaml` following Bitol ODCS structure.
2. Every Silver table MUST include the 7 global/lineage columns (`entity_id`, `country_code`, `currency_code`, `fx_rate_date`, `amount_local`, `amount_reporting_usd`, `_lineage_sha256`).
3. Follow `dbt-labs/corp` SQL style: modular CTEs (`src -> stg -> int -> mart`), explicit aliases, lowercase keywords or consistent upper keywords, zero `SELECT *` in marts.
4. Never use `eval()` to check DQ formulas; use `apps/core/odcs.py`'s safe arithmetic identity checker.

## Verification
Run `python harness/gates/05_odcs_ibcs_eval.py`.
