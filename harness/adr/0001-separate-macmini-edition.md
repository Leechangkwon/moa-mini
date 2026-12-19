# ADR-0001: Separate Mac mini Edition (`MOA-Mini`) Using `e:\MOA` as Reference Library

- **Status**: Accepted (2026-12-16)
- **Context**: `e:\MOA` contains personal community/travel/memories features, legacy PHP history, ERP proxy bindings, and 109 tables. On Jan 4, the user joins Zeronate and receives a dedicated Mac mini for company data archiving, clinic/CEO reporting, global expansion, and investor IR.
- **Decision**: Keep `e:\MOA` untouched as a verified reference library. Build `MOA-Mini` in an independent repository at `e:\moa-mini\` as a clean, standalone cross-platform codebase (Windows dev/test -> Mac mini deployment) that extracts MOA's proven SQL/report packs, Excalidraw review board, FP&A engine, and strict CSP/security lint rules.
- **Consequences**: Zero risk of breaking `e:\MOA`; slim ~15-table schema; fast Windows verification via Python 3.12 + DuckDB + Node before Jan 4 handoff.
