---
name: compound-loop
description: >-
  Guides the Brainstorm, Spec, TDD, Independent Review, and Compound workflow for
  feature sprints and self-evolution cycles in MOA-Mini. Use at the start or end of
  a sprint or evolution cycle. Do NOT use for quick read-only questions.
---

# Skill: Compound Engineering Loop (`compound-loop`)

## When to Load
Load at the start and end of every feature sprint or self-evolution cycle.

## Workflow (`Brainstorm -> Spec -> TDD -> Independent Review -> Compound`)
1. **Spec**: Update `harness/specs/` before writing implementation code.
2. **TDD**: Write failing deterministic tests in `tests/` or `harness/gates/` first.
3. **Implement**: Write minimal cross-platform code (`pathlib.Path`, NFC, LF).
4. **Independent Review**: Run `python harness/runner.py` and inspect `git diff` against `constitution.md` in a clean checklist pass.
5. **Compound**: Record any new invariant or failure mode into `harness/gates/`, `contracts/memories/`, or the relevant `SKILL.md` so the same defect cannot recur.

## Verification
`python harness/runner.py` and `pytest tests -v` must both exit `0`.
