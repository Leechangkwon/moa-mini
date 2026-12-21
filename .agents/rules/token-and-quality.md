---
trigger: model_decision
description: Apply when planning multi-step edits, reducing context or token usage, summarizing large logs or JSON payloads, or verifying code changes in moa-mini.
---

# Token & Quality Discipline

## Prompt Caching Stability
- Keep stable instructions, tool schemas, and reference context in the static prefix.
- Avoid placing dynamic timestamps, random IDs, or volatile counters at the top of prompts, rules, or reusable context files.
- Append task-specific details at the end so prefix caches remain valid across turns.

## Context Isolation & Terse Output
- Isolate bulky exploration, test output, or log parsing in a focused step or subagent and return only the distilled finding.
- Prefer diff-based edits (`edit_file`) over rewriting entire unchanged files.
- Enforce strict minimal-diff boundaries: do not modify unrelated files, comments, or formatting outside the requested scope.
- Filter large logs or raw JSON payloads with targeted Python/PowerShell commands before pasting results into context.
- Keep responses terse and evidence-led: cite exact file paths, line numbers, and real command outputs.

## Engineering Discipline
- **Exact or document:** Use verified APIs, flags, schema columns, and file paths; state assumptions explicitly when unavoidable.
- **Baseline:** Capture the current passing/failing state before modifying behavior.
- **Red then green:** Reproduce the defect or add a failing test in `tests/` or `harness/gates/` first, apply the minimal fix, then verify green.
- **Rule holds the how, doc holds the why:** Keep actionable procedures inside `.agents/rules/` and `harness/skills/`; keep architectural rationale inside `harness/adr/` and `harness/specs/`.
- **Local open-weight caution:** Restrict local coding weights (e.g., Muse Glimmer 1.5 with `trust_remote_code=False` and `safetensors`) to non-PHI refactoring/tests, cross-checking design and facts with frontier models + the 6-Gate harness.

## Verification & Compound Loop
- Run `python harness/runner.py` (all 6 deterministic gates) and `pytest tests -v` after behavioral changes; run `node harness/gates/06_browser_modern.mjs` after UI changes.
- Keep `harness/constitution.md` (`<= 80` lines) and `harness/guidance-matrix.csv` (`>= 30` rows) intact so Gate 02 stays valid.
- When a new invariant or failure mode is discovered, record it in `harness/gates/`, `contracts/memories/`, or the relevant `SKILL.md` (see `compound-loop` skill).
- Do not introduce unrequested npm packages, `package.json`, or unverified external token-optimizer tools.
