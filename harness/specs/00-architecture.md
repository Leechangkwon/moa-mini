# Architecture Spec: MOA-Mini (Mac mini Standalone Edition)

## 1. Boundary & Design Philosophy
- `MOA-Mini` extracts proven report packs, Excalidraw review boards, FP&A calculators, and strict CSP/security patterns from `e:\MOA` into a clean, single-purpose enterprise platform for Zeronate.
- Excluded from `MOA-Mini`: personal story/travel/cafe modules, legacy PHP compatibility, ERP proxy, and 109 legacy tables.
- Target runtime footprint on Mac mini: < 1.0 GB steady-state RAM (FastAPI + PostgreSQL 16 + Caddy), with DuckDB in-process and Ollama/MLX loaded on-demand.

## 2. Four Core Surfaces + Unified Inbox & MCP
1. `/archive` — Multi-source unified search (EMR/ERP, Notion, Figma, Daou, JANDI, Kakao, Files) with DuckDB metrics + FTS/vector RRF ranking and SHA-256 lineage graph.
2. `/reports` — Hospital Daily Flash (2-slide), Monthly Board/CEO Pack (4-slide), and Figma design review with Excalidraw annotation and 10-second feedback chips (`kpi_formula`, `item_add`, `narrative`, `task`, `approve_golden`).
3. `/evolve` — Closed-loop self-evolution console displaying signals, Before/After diffs, 5-Gate Shadow Eval scorecards, 1-click promotion (`v+1`), and `anti_pattern` rejection memory.
4. `/ir` — Multilingual (`ko`/`en`/`ja`) & multi-currency (`KRW`/`USD`) Investor Data Room with immutable monthly snapshot locks (`locked_at`) and 1-click DD lineage proof.
5. Unified Messenger & MCP — JANDI topic webhooks (`/찾기`, `/기록`, `/요약`, `/피드백`, `/승인목록`), official Kakao Biz Channel 1:1 OTP-bound replies, Daou IMAP/SMTP, and 6 scoped FastMCP tools.
