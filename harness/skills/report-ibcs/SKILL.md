---
name: report-ibcs
description: >-
  Enforces IBCS SUCCESS rules, deterministic KPI encoding, NaN-free outputs, 5-Gate
  Shadow Eval, and dual ko/en locked snapshot reporting. Use when generating or
  editing Daily Flash (2-slide), Monthly CEO Pack (4-slide), or Investor IR packs.
---

# Skill: IBCS & Executive / IR Reporting (`report-ibcs`)

## When to Load
Load when generating Daily Flash (2-slide), Monthly CEO Pack (4-slide), or Multilingual Investor IR packs.

## Non-Negotiable Rules
1. Apply IBCS `SUCCESS` rules: explicit entity, period, KPI title, and unit (`KRW`/`USD`/`%`) in headers.
2. Encode Actual (solid), Forecast (hatched/dashed), Plan/BP (outline/marker), and Variance (green favorable / red unfavorable) consistently.
3. Never emit `NaN`, `Infinity`, or `undefined` in tables, SVGs, or ECharts payloads.
4. Run `eval_gate.evaluate_proposal` (G1..G5) before promoting any template, glossary, or SQL change; verify Golden Set unmodified KPIs stay within `0.01%`.
5. Support dual `ko`/`en` output from the same locked `archive_closed_snapshots` payload.

## Verification
Run `python harness/gates/05_odcs_ibcs_eval.py`.
