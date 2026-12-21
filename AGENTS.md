# AGENTS.md

Lean always-on guidance for `MOA-Mini` (Windows dev/test -> Apple Silicon Mac mini production). Detailed specs live in `harness/`, `DESIGN.md`, and `.agents/rules/`.

**Precedence**: Direct chat instruction > Project local (`AGENTS.md` / `harness/` / `.agents/`) > Shared playbooks (`ai-playbooks`) > Model defaults.

## Core Commands
- Harness (all 6 gates): `python harness/runner.py`
- AI guideline scorecard: `python -m apps.ops.ai_guideline_scorecard`
- Browser/UI gate: `node harness/gates/06_browser_modern.mjs`
- Tests: `pytest tests -v`
- Local dev server: `python -m apps.web.server` (`http://127.0.0.1:8787`)
- Optional `just` recipes: see `justfile` (`verify`, `ingest-demo`, `evolve-demo`, `backup-verify`, `dd-package`)

## Constitution Summary (Source of Truth: `harness/constitution.md`)
- **R1–R2 Authz & PHI**: Enforce 3D server authz (`Role x EntityScope x Sensitivity`) in SQL `WHERE` clauses. Never expose `L0_BRONZE_PHI` to web, API, search, MCP, or external LLMs.
- **R3–R4 Numbers & CSP**: Compute KPIs deterministically via SQL/DuckDB only. Use pure DOM (`createElement` + `textContent`) with strict CSP — zero `innerHTML`, `eval`, inline `style=""`, or external CDNs.
- **R5–R8 Boundaries & Evolution**: Official connectors only (no unofficial Kakao bots). Sandbox AI proposals (`READ_ONLY` DuckDB, 5-Gate Eval, HITL, 3-strike CircuitBreaker). Locked IR snapshots are immutable.
- **R9–R10 Portability & Audit**: Use `pathlib.Path`, NFC-normalized filenames, UTF-8 LF line endings (`*.ps1` CRLF), hash-chained audit logs, and clean Git (zero secrets or real PHI).

## Scope & Security Hygiene
- Make the minimal scoped change needed; follow existing conventions before adding abstractions or dependencies (do not add `package.json` unless requested).
- Never read, print, commit, or expose `.env` (`.env.example` is safe), credentials, tokens, or `data/` bronze/PHI files.
- Never run unverified remote install scripts (`curl|sh`, `iwr|iex`) or untrusted optimizer packs (e.g., `Smart-Token-Optimizer-2026`).
- Verify package names exist in the official registry before installing (mitigate Slopsquatting), review third-party MCP servers/skills (`SANDWORM_MODE`, `GlassWorm`, `ClawHavoc`), and never extract Antigravity OAuth tokens to unofficial tools.
- For local model weights, enforce `trust_remote_code=False` and `safetensors`; never bypass shell deny rules via heredoc, pipe-to-shell, or encoded commands.
- Keep `.agents/hooks.json`, `.agents/scripts/safe-gate.js`, `.agents/scripts/post-tool-trim.js`, and `harness/` gates intact unless explicitly asked to modify them.

## Verification Habit
- Run relevant deterministic checks (`python harness/runner.py`, `pytest tests -v`, `node harness/gates/06_browser_modern.mjs`) before claiming completion.
- Report exact command results concisely; never claim skipped checks passed.

## On-Demand Routing
- Engineering discipline & context hygiene: `.agents/rules/token-and-quality.md`
- UI, Korean typography, CSP & executive/IR HTML: `.agents/rules/ui-and-pt-html.md` and `DESIGN.md`
- Full constitution, matrix & domain specs: `harness/constitution.md`, `harness/guidance-matrix.csv`, `harness/specs/`
- Domain skills (auto-discovered via `.agents/skills.json`): `harness/skills/`
