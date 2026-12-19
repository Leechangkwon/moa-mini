# Spec 03: Self-Evolution Engine & 5-Gate Shadow Eval

## 1. Signal Sources (`evolve_signals`)
- Report feedback tags (`kpi_formula`, `item_add`, `narrative`, `task`, `approve_golden`), Figma vs Gold numeric mismatches (Loop D), ODCS schema drift (Loop A), zero-hit search queries (Loop C), messenger AI-draft edit diffs.

## 2. 5-Gate Shadow Eval (`apps/core/eval_gate.py`)
1. **G1 (SQL Safety & Syntax)**: Read-only `SELECT`/`WITH` only; zero write/DDL/external-access keywords.
2. **G2 (ODCS Data Quality)**: Required columns, unique primary keys, non-negative bounds, and deterministic `formula_sanity` identities pass 100%.
3. **G3 (PHI & XSS Security)**: Zero PHI scan hits across output rows and HTML; zero `<script`, `on*=`, `innerHTML`, or `javascript:`.
4. **G4 (Golden Set Regression)**: Unmodified Golden KPIs must stay within `<= 0.01%` relative delta; modified KPIs explicitly itemized in Diff.
5. **G5 (IBCS Report Check)**: Valid period/unit metadata, explicit variance markers, and zero `NaN`/`Infinity`/`undefined`.

## 3. Safety Caps
- `CircuitBreaker`: max 3 repair strikes per signal -> escalate `blocked-*.md`.
- Daily max 20 proposals, max 15m nightly batch duration, `L0`/`L1` blocked from external cloud LLMs.
